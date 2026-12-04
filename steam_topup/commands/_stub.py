import sys


def not_ready(command: str, stage: int) -> int:
    print(f"'{command}' is not implemented yet: planned for stage {stage}", file=sys.stderr)
    return 3
