#!/usr/bin/env python3
"""Stage the Passport fix only from a fully verified production source tree.

Reads the 200 explicit public source inputs, never environment files or data.
No deployment occurs. Missing or mismatched inputs stop before output creation.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence/tasks/PASSPORT_TTS_FIX_20261023"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    args = parser.parse_args()
    baseline = args.baseline.resolve(strict=True)
    manifest = json.loads((EVIDENCE / "source-baseline.json").read_text())
    expected = manifest["baselineInputs"]
    failures = []
    for relative, sha in expected.items():
        source = baseline / relative
        if not source.is_file() or source.is_symlink() or not source.resolve().is_relative_to(baseline):
            failures.append({"path": relative, "issue": "missing or unsafe source path"})
        elif digest(source) != sha:
            failures.append({"path": relative, "issue": "production source hash mismatch"})
    if failures:
        print(json.dumps({"staged": False, "expectedRuntimeRevision": manifest["runtimeRevision"], "failures": failures}, indent=2))
        raise SystemExit(1)
    overlays = json.loads((EVIDENCE / "overlay-manifest.json").read_text())
    for relative, checks in overlays.items():
        source = EVIDENCE / "source-overlay" / relative
        if digest(source) != checks["candidateSha256"]:
            raise SystemExit("reviewed overlay changed: " + relative)
        if relative in expected and checks["baselineSha256"] != expected[relative]:
            raise SystemExit("patch was prepared against a different production input: " + relative)
    output = Path(tempfile.mkdtemp(prefix="growdesk-passport-hotfix-", dir="/tmp"))
    for relative in expected:
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(baseline / relative, target)
    for relative in overlays:
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(EVIDENCE / "source-overlay" / relative, target)
    print(json.dumps({"staged": True, "candidate": str(output), "productionInputsVerified": len(expected),
                      "sourceOverlayFiles": len(overlays), "deployed": False}, indent=2))


if __name__ == "__main__":
    main()
