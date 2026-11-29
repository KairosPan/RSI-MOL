"""Physical GPU profiles for the BACE1 judge and owner-side validation."""

import re


GPU_PROFILES = {
    "A100": {"family": "A100", "compute_capability": [8, 0], "minimum_memory_mib": 38912},
    "L4": {"family": "L4", "compute_capability": [8, 9], "minimum_memory_mib": 22000},
}
NAMES = {"A100": r"(?:NVIDIA )?A100(?:[- ].+)?", "L4": r"(?:NVIDIA )?L4"}


def gpu_matches(profile, name, memory_bytes, capability):
    if not isinstance(profile, dict) or not isinstance(profile.get("family"), str):
        return False
    family = profile.get("family")
    return (
        profile == GPU_PROFILES.get(family)
        and isinstance(name, str)
        and bool(re.fullmatch(NAMES[family], name.strip()))
        and type(memory_bytes) is int
        and memory_bytes >= profile["minimum_memory_mib"] * 1024**2
        and capability == profile["compute_capability"]
    )
