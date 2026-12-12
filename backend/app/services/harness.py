from collections import Counter, deque
from hashlib import sha256
import json
from typing import TypedDict


class AgentCall(TypedDict):
    tool: str
    argsHash: str
    cost: int


def args_hash(args: dict) -> str:
    canonical = json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def runAgent(calls: list[AgentCall], budget: int, K: int, M: int) -> dict:
    if K <= 0 or M <= 0:
        raise ValueError("K and M must be positive")
    if budget < 0:
        raise ValueError("budget must be nonnegative")

    remaining = budget
    window = deque()
    counts = Counter()
    executed = []

    for index, call in enumerate(calls):
        cost = call["cost"]
        if cost < 0:
            raise ValueError("cost must be nonnegative")
        if cost > remaining:
            return {"status": "budget_exceeded", "executed": executed, "remaining": remaining}

        signature = (call["tool"], call["argsHash"])
        if len(window) == K:
            old = window.popleft()
            counts[old] -= 1
            if counts[old] == 0:
                del counts[old]
        window.append(signature)
        counts[signature] += 1

        if counts[signature] >= M:
            return {"status": "loop_detected", "executed": executed, "remaining": remaining}

        remaining -= cost
        executed.append(index)

    return {"status": "completed", "executed": executed, "remaining": remaining}
