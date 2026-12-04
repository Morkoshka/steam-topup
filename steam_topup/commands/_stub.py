import sys


def not_ready(command: str, stage: int) -> int:
    print(f"'{command}' is not implemented yet: stage {stage} of docs/plan.md", file=sys.stderr)
    return 3
