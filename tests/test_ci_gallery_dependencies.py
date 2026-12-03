"""The shared gallery bundle must be verified before privileged installation."""

from __future__ import annotations

import hashlib
import io
import json
from http.client import IncompleteRead

import pytest
from scripts import ci_gallery_dependencies as deps


@pytest.fixture
def bundle(tmp_path):
    data = b"pinned Ubuntu package"
    package = {
        "name": "ffmpeg",
        "version": "1:1.0-1",
        "architecture": "amd64",
        "filename": "ffmpeg_1.0-1_amd64.deb",
        "size": len(data),
        "sha512": hashlib.sha512(data).hexdigest(),
        "url": "https://archive.ubuntu.com/ubuntu/pool/universe/f/ffmpeg/test.deb",
    }
    lock = tmp_path / "lock.json"
    lock.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "platform": "ubuntu-24.04-amd64",
                "snapshot": "20261027T000000Z",
                "packages": [package],
            }
        )
    )
    directory = tmp_path / "bundle"
    directory.mkdir()
    (directory / package["filename"]).write_bytes(data)
    return lock, directory, package


def test_valid_cache_does_not_contact_package_servers(bundle, monkeypatch):
    lock, directory, _ = bundle
    monkeypatch.setattr(deps, "urlopen", lambda *a, **kw: pytest.fail("cache hit used network"))
    deps.download(directory, deps.load_lock(lock))


def test_cold_download_is_reused_without_another_request(bundle, monkeypatch):
    lock, directory, package = bundle
    data = (directory / package["filename"]).read_bytes()
    (directory / package["filename"]).unlink()
    requests = []

    class Response(io.BytesIO):
        def geturl(self):
            return package["url"]

    def fetch(url, *, timeout):
        requests.append((url, timeout))
        return Response(data)

    monkeypatch.setattr(deps, "urlopen", fetch)
    deps.download(directory, deps.load_lock(lock))
    deps.download(directory, deps.load_lock(lock))
    assert requests == [(deps.load_lock(lock)[0][deps.SNAPSHOT_URL], 20)]
    assert (directory / package["filename"]).stat().st_mode & 0o777 == 0o644


def test_download_corruption_never_enters_artifact(bundle, monkeypatch):
    lock, directory, package = bundle
    (directory / package["filename"]).unlink()

    class Response(io.BytesIO):
        def geturl(self):
            return package["url"]

    monkeypatch.setattr(deps, "urlopen", lambda *a, **kw: Response(b"corrupt package"))
    with pytest.raises(RuntimeError):
        deps.download(directory, deps.load_lock(lock))
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("damage", ["content", "missing", "extra", "symlink"])
def test_install_rejects_bad_bundle_before_running_any_command(bundle, monkeypatch, damage):
    lock, directory, package = bundle
    path = directory / package["filename"]
    if damage == "content":
        path.write_bytes(b"modified Ubuntu package")
    elif damage == "missing":
        path.unlink()
    elif damage == "extra":
        (directory / "unreviewed.deb").write_bytes(b"extra package")
    else:
        original = directory.parent / "outside.deb"
        path.rename(original)
        path.symlink_to(original)
    monkeypatch.setattr(deps.subprocess, "run", lambda *a, **kw: pytest.fail("unverified code ran"))
    with pytest.raises(ValueError):
        deps.install(directory, deps.load_lock(lock))


@pytest.mark.parametrize("filename", ["../escape.deb", "/tmp/escape.deb", "-option.deb"])
def test_lock_rejects_unsafe_package_filenames(bundle, filename):
    lock, _, _ = bundle
    data = json.loads(lock.read_text())
    data["packages"][0]["filename"] = filename
    lock.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        deps.load_lock(lock)


def test_lock_rejects_untrusted_sources_and_duplicate_files(bundle):
    lock, _, _ = bundle
    data = json.loads(lock.read_text())
    data["packages"][0]["url"] = "https://example.org/ffmpeg.deb"
    lock.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        deps.load_lock(lock)
    data["packages"][0]["url"] = "https://archive.ubuntu.com/ubuntu/pool/test.deb"
    data["packages"].append(data["packages"][0])
    lock.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        deps.load_lock(lock)


def test_refresh_fails_closed_on_incomplete_or_untrusted_indexes(bundle, monkeypatch):
    lock, _, _ = bundle
    original = lock.read_bytes()

    def reject_indexes(command, **kwargs):
        config = deps.Path(command[2]).read_text()
        assert 'APT::Update::Error-Mode "any";' in config
        assert 'Acquire::Check-Valid-Until "true";' in config
        assert 'Acquire::AllowInsecureRepositories "false";' in config
        raise deps.subprocess.CalledProcessError(100, command)

    monkeypatch.setattr(deps.subprocess, "run", reject_indexes)
    with pytest.raises(deps.subprocess.CalledProcessError):
        deps.refresh_lock(lock)
    assert lock.read_bytes() == original


@pytest.mark.parametrize("first_response", [b"short", b"x" * len(b"pinned Ubuntu package")])
def test_download_retries_unverified_snapshot_response(bundle, monkeypatch, first_response):
    lock, directory, package = bundle
    path = directory / package["filename"]
    data = path.read_bytes()
    path.unlink()
    requests = []

    class Response(io.BytesIO):
        def geturl(self):
            return requests[-1]

    def fetch(url, *, timeout):
        requests.append(url)
        return Response(first_response if len(requests) == 1 else data)

    monkeypatch.setattr(deps, "urlopen", fetch)
    deps.download(directory, deps.load_lock(lock))
    assert len(requests) == 2
    assert requests == [deps.load_lock(lock)[0][deps.SNAPSHOT_URL]] * 2
    assert path.read_bytes() == data
    assert [p.name for p in directory.iterdir()] == [package["filename"]]


def test_download_rejects_redirect_outside_official_hosts(bundle, monkeypatch):
    lock, directory, package = bundle
    path = directory / package["filename"]
    data = path.read_bytes()
    path.unlink()

    class Response(io.BytesIO):
        def geturl(self):
            return "https://example.org/package.deb"

    monkeypatch.setattr(deps, "urlopen", lambda *a, **kw: Response(data))
    with pytest.raises((ValueError, RuntimeError)):
        deps.download(directory, deps.load_lock(lock))
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("corrupt_snapshot", [False, True])
def test_download_uses_only_dated_snapshot_and_verifies_bytes(
    bundle, monkeypatch, corrupt_snapshot
):
    lock, directory, package = bundle
    path = directory / package["filename"]
    data = path.read_bytes()
    path.unlink()
    requests = []
    snapshot_url = (
        "https://snapshot.ubuntu.com/ubuntu/20261027T000000Z/pool/universe/f/ffmpeg/test.deb"
    )

    class Response(io.BytesIO):
        def geturl(self):
            return snapshot_url

    def fetch(url, *, timeout):
        requests.append(url)
        return Response(b"x" * len(data) if corrupt_snapshot else data)

    monkeypatch.setattr(deps, "urlopen", fetch)
    if corrupt_snapshot:
        with pytest.raises(RuntimeError):
            deps.download(directory, deps.load_lock(lock))
        assert list(directory.iterdir()) == []
    else:
        deps.download(directory, deps.load_lock(lock))
        assert path.read_bytes() == data
    assert requests == [snapshot_url] * (2 if corrupt_snapshot else 1)


@pytest.mark.parametrize("snapshot", [None, 123, [], {}, "latest", "20261327T000000Z", "../escape"])
def test_lock_rejects_missing_or_invalid_snapshot(bundle, snapshot):
    lock, _, _ = bundle
    data = json.loads(lock.read_text())
    if snapshot is None:
        del data["snapshot"]
    else:
        data["snapshot"] = snapshot
    lock.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        deps.load_lock(lock)


@pytest.mark.parametrize("error", [ConnectionResetError("reset"), IncompleteRead(b"short", 20)])
def test_download_retries_interrupted_body_without_promoting_partial(bundle, monkeypatch, error):
    lock, directory, package = bundle
    path = directory / package["filename"]
    data = path.read_bytes()
    path.unlink()
    requests = []

    class Response(io.BytesIO):
        def geturl(self):
            return requests[-1]

        def read1(self, size):
            if len(requests) == 1:
                if self.tell() == 0:
                    return super().read1(3)
                raise error
            return super().read1(size)

    def fetch(url, *, timeout):
        requests.append(url)
        return Response(data)

    monkeypatch.setattr(deps, "urlopen", fetch)
    deps.download(directory, deps.load_lock(lock))
    assert requests == [deps.load_lock(lock)[0][deps.SNAPSHOT_URL]] * 2
    assert path.read_bytes() == data
    assert [p.name for p in directory.iterdir()] == [package["filename"]]
