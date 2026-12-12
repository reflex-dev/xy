"""Shared stdlib-only dependency checks for xy release artifacts."""

from __future__ import annotations

import re
from email.message import Message

BASE_DEPENDENCY_FLOORS = (("anywidget", "0.9"), ("numpy", "1.24"))
MATPLOTLIB_REQUIREMENT = "Requires-Dist: matplotlib>=3.11,<3.12; extra == 'matplotlib'"
# TEMPORARY, paired with the git requirement in pyproject.toml's `reflex`
# extra (spec/design/reflex-integration.md, Status): the data plane needs
# Reflex's unreleased channel transport, so the extra names an immutable commit
# of reflex-dev/reflex#6932 instead of a version floor, and PyPI refuses an
# artifact carrying it at upload. Restore the exact floor check when channels
# are released.
REFLEX_REQUIREMENT = (
    "Requires-Dist: reflex @ git+https://github.com/benedikt-bartscher/reflex.git@<commit> ; "
    "extra == 'reflex'"
)


def _dependency_name(requirement: str) -> str:
    requirement = requirement.split(";", 1)[0].strip()
    match = re.match(r"([A-Za-z0-9_.-]+)", requirement)
    return "" if match is None else match.group(1).replace("_", "-").lower()


def _is_valid_base_requirement(requirement: str, package: str, minimum: str) -> bool:
    """Require the exact stable numeric floor, without markers or conflicts."""
    match = re.fullmatch(
        rf"\s*{re.escape(package)}\s*"
        rf">=\s*(?P<version>[0-9]+(?:\.[0-9]+)*)\s*",
        requirement,
        flags=re.IGNORECASE,
    )
    if match is None:
        return False
    version = tuple(int(part) for part in match.group("version").split("."))
    floor = tuple(int(part) for part in minimum.split("."))
    width = max(len(version), len(floor))
    return version + (0,) * (width - len(version)) == floor + (0,) * (width - len(floor))


def _is_exact_reflex_extra(requirement: str) -> bool:
    """Accept whitespace/quote normalization, but only a full commit: no branch,
    tag or short hash, which would let the requirement move under a release."""
    return bool(
        re.fullmatch(
            r"\s*reflex\s*@\s*git\+https://github\.com/benedikt-bartscher/reflex\.git"
            r"@[0-9a-f]{40}\s*;\s*extra\s*==\s*['\"]reflex['\"]\s*",
            requirement,
            flags=re.IGNORECASE,
        )
    )


def _is_exact_matplotlib_extra(requirement: str) -> bool:
    """Accept normalized specifier ordering, but no broader version range."""
    compact = re.sub(r"\s+", "", requirement.lower()).replace('"', "'")
    if _dependency_name(requirement) != "matplotlib" or ";" not in compact:
        return False
    specifier, marker = compact.split(";", 1)
    constraints = set(specifier.removeprefix("matplotlib").split(","))
    return constraints == {">=3.11", "<3.12"} and marker in {
        "extra=='matplotlib'",
        "'matplotlib'==extra",
    }


def dependency_metadata_errors(metadata: Message) -> list[str]:
    """Return violations of xy's base/optional dependency metadata policy."""
    requirements = metadata.get_all("Requires-Dist") or []
    errors: list[str] = []

    for package, minimum in BASE_DEPENDENCY_FLOORS:
        package_requirements = [
            requirement for requirement in requirements if _dependency_name(requirement) == package
        ]
        if len(package_requirements) != 1 or not _is_valid_base_requirement(
            package_requirements[0], package, minimum
        ):
            errors.append(
                f"Requires-Dist: {package}>={minimum} "
                "(exactly one requirement, with no conflicts; exact stable lower bound required)"
            )

    reflex_requirements = [
        requirement for requirement in requirements if _dependency_name(requirement) == "reflex"
    ]
    if len(reflex_requirements) != 1 or not _is_exact_reflex_extra(reflex_requirements[0]):
        errors.append(f"{REFLEX_REQUIREMENT} (exactly one requirement, with no conflicts)")

    matplotlib_requirements = [
        requirement for requirement in requirements if _dependency_name(requirement) == "matplotlib"
    ]
    if len(matplotlib_requirements) != 1 or not _is_exact_matplotlib_extra(
        matplotlib_requirements[0]
    ):
        errors.append(f"{MATPLOTLIB_REQUIREMENT} (exactly one requirement, with no conflicts)")

    base_floors = dict(BASE_DEPENDENCY_FLOORS)
    unexpected_requirements = []
    for requirement in requirements:
        name = _dependency_name(requirement)
        base_minimum = base_floors.get(name)
        if base_minimum is not None and _is_valid_base_requirement(requirement, name, base_minimum):
            continue
        if _is_exact_reflex_extra(requirement):
            continue
        if _is_exact_matplotlib_extra(requirement):
            continue
        unexpected_requirements.append(requirement)
    if unexpected_requirements:
        errors.append(
            "only xy base dependencies plus the Matplotlib and Reflex extras in Requires-Dist "
            f"({unexpected_requirements})"
        )

    provided_extras = {extra.strip().lower() for extra in metadata.get_all("Provides-Extra") or []}
    if provided_extras != {"matplotlib", "reflex"}:
        errors.append(f"Provides-Extra: matplotlib and reflex (got {sorted(provided_extras)})")
    return errors
