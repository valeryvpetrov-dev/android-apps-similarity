"""Verified APK signer certificates for explanations, never similarity scores.

The verifier selects the current signer(s) for API 36. Certificate identity is
SHA-256 of DER, as reported by Android SDK apksigner, not a digest of a PKCS#7
container or APK Signing Block. Historical rotation certificates, source stamps
and certificate-chain issuers are not current signer identities. This does not
claim signature validity or signer equivalence on every Android platform.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

VERIFICATION_API_LEVEL = 36
VERIFICATION_TIMEOUT_SECONDS = 20
_SIGNER_COUNT = re.compile(r"Number of signers: ([1-9][0-9]*)")
_SIGNER_DIGEST = re.compile(r"Signer #([1-9][0-9]*) certificate SHA-256 digest: ([0-9a-fA-F]{64})")


def resolve_apksigner() -> Path | None:
    """Use an explicit executable, PATH, then installed Android SDK build tools."""
    explicit = os.environ.get("APKSIGNER_PATH")
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() and os.access(path, os.X_OK) else None
    from_path = shutil.which("apksigner")
    if from_path:
        return Path(from_path)
    roots = [os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME"),
             str(Path.home() / "Library/Android/sdk"), str(Path.home() / "Android/Sdk")]
    for root in roots:
        if not root:
            continue
        candidates = []
        for executable in (Path(root).expanduser() / "build-tools").glob("*/apksigner"):
            version = executable.parent.name
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", version) and os.access(executable, os.X_OK):
                candidates.append((tuple(int(part) for part in version.split(".")), executable))
        if candidates:
            return max(candidates)[1]
    return None


def extract_signing_certificates(apk_path: str | Path | None) -> dict[str, Any]:
    """Return a complete verified signer set, or explicit unknown without hashes.

    A false change flag must not be interpreted as equality when status is
    unknown. An unavailable verifier or malformed/unsigned APK is not a fallback
    to hashing a signature container. The legacy scoring extractor is separate.
    """
    result: dict[str, Any] = {
        "status": "unknown", "sha256s": [], "reason": "input_missing",
        "verification_api_level": VERIFICATION_API_LEVEL, "verifier": None,
    }
    if apk_path is None or not Path(apk_path).is_file():
        return result
    verifier = resolve_apksigner()
    if verifier is None:
        result["reason"] = "verifier_unavailable"
        return result
    result["verifier"] = str(verifier)
    command = [str(verifier), "verify", "--verbose", "--print-certs",
               "--min-sdk-version", str(VERIFICATION_API_LEVEL),
               "--max-sdk-version", str(VERIFICATION_API_LEVEL), str(Path(apk_path).resolve())]
    environment = dict(os.environ)
    environment["LC_ALL"] = "C"
    try:
        completed = subprocess.run(command, capture_output=True, text=True,
                                   timeout=VERIFICATION_TIMEOUT_SECONDS, env=environment)
    except subprocess.TimeoutExpired:
        result["reason"] = "verifier_timeout"
        return result
    except OSError:
        result["reason"] = "verifier_execution_failed"
        return result
    if completed.returncode != 0:
        result["reason"] = "verification_failed"
        return result
    counts = []
    signers: dict[int, str] = {}
    for line in completed.stdout.splitlines():
        count = _SIGNER_COUNT.fullmatch(line.strip())
        if count:
            counts.append(int(count.group(1)))
        signer = _SIGNER_DIGEST.fullmatch(line.strip())
        if signer:
            index = int(signer.group(1))
            if index in signers:
                result["reason"] = "ambiguous_verifier_output"
                return result
            signers[index] = signer.group(2).lower()
    if len(counts) != 1 or sorted(signers) != list(range(1, counts[0] + 1)):
        result["reason"] = "incomplete_verifier_output"
        return result
    result.update(status="verified", sha256s=sorted(set(signers.values())), reason=None)
    return result
