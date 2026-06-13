from __future__ import annotations

from typing import Any


def encode_call(signature: str, arg_types: list[str], args: list[Any]) -> str:
    try:
        from eth_abi import encode
        from eth_utils import keccak
    except Exception as exc:  # pragma: no cover - 运行时缺依赖时给出清晰错误
        raise RuntimeError("缺少 eth-abi/eth-utils，无法生成真实 EVM calldata") from exc
    selector = keccak(text=signature)[:4]
    return "0x" + (selector + encode(arg_types, args)).hex()


def to_wei_decimal(amount: str, decimals: int) -> int:
    whole, _, frac = amount.partition(".")
    frac = (frac + "0" * decimals)[:decimals]
    return int(whole or "0") * (10**decimals) + int(frac or "0")


def deadline(seconds_from_now: int = 900) -> int:
    import time

    return int(time.time()) + seconds_from_now

