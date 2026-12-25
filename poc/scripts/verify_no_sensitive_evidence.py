from pathlib import Path
import sys

from arbw_poc.sensitive_scan import scan_paths


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
    findings = scan_paths(root.resolve())
    for path, label in findings:
        print(f"{path}: forbidden {label}", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
