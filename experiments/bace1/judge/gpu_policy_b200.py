"""Hardware identities for the laboratory B200 judge."""

import re


B200 = {"family": "B200", "compute_capability": [10, 0], "minimum_memory_mib": 170000}
GPU_UUID = re.compile(r"GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
MIG90 = {
    "family": "B200", "compute_capability": [10, 0], "partition": "b200-mig90",
    "minimum_memory_mib": 78000, "maximum_memory_mib": 96000,
    "mig_profiles": ["3g.90gb", "4g.90gb"],
}
B200_NAME = r"(?:NVIDIA )?B200(?:[- ](?:SXM\d+(?:[- ]180GB)?|180GB))?"
MIG_NAME = re.compile(B200_NAME + r"(?: MIG (?P<shape>[34]g\.90gb))?", re.IGNORECASE)
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


def gpu_matches(profile, name, memory_bytes, capability):
    if profile == MIG90:
        return (isinstance(name, str) and bool(MIG_NAME.fullmatch(name.strip()))
                and capability == MIG90["compute_capability"] and type(memory_bytes) is int
                and MIG90["minimum_memory_mib"] * 1024**2 <= memory_bytes <= MIG90["maximum_memory_mib"] * 1024**2)
    return (
        profile == B200
        and isinstance(name, str)
        and bool(re.fullmatch(r"(?:NVIDIA )?B200", name.strip()))
        and type(memory_bytes) is int
        and memory_bytes >= B200["minimum_memory_mib"] * 1024**2
        and capability == B200["compute_capability"]
    )


def environment_matches(profile, env):
    if (profile != MIG90 or not gpu_matches(profile, env.get("gpu"), env.get("gpu_memory_bytes"),
                                            env.get("compute_capability"))):
        return False
    suffix = MIG_NAME.fullmatch(env["gpu"].strip()).group("shape")
    shape = env.get("mig_profile")
    return (env.get("gpu_family") == "B200" and env.get("slurm_partition") == profile["partition"]
            and env.get("mig_mode") == "Enabled" and shape in profile["mig_profiles"]
            and (not suffix or suffix.lower() == shape)
            and type(env.get("sm_count")) is int and env["sm_count"] > 0)


def mig_devices(listing):
    """Map each listed MIG device UUID to its parent B200 and actual instance profile."""
    parent = None
    instances = {}
    for line in listing.splitlines():
        if line.startswith("GPU "):
            match = re.fullmatch(r"GPU \d+: (" + B200_NAME + r") \(UUID: (GPU-" + UUID + r")\)",
                                 line.strip(), re.IGNORECASE)
            parent = match.group(2) if match else None
        elif parent:
            match = re.fullmatch(r"MIG (\S+)\s+Device\s+\d+:\s*\(UUID:\s*MIG-(" + UUID + r")\)",
                                 line.strip(), re.IGNORECASE)
            if match:
                instances[match.group(2).lower()] = (parent, match.group(1).lower())
    return instances
