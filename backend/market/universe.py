"""Dashboard symbols. Tokens are never hard-coded.

Sector entries are labels plus candidate tradingsymbols. A candidate is used
only when that exact exchange + tradingsymbol is present in the synced dump.
"""

from __future__ import annotations

from dataclasses import dataclass

# (exchange, label, candidate tradingsymbols)
HEADLINE: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("NSE", "NIFTY 50", ("NIFTY 50",)),
    ("NSE", "NIFTY BANK", ("NIFTY BANK",)),
    ("BSE", "SENSEX", ("SENSEX",)),
)

SECTORS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("NSE", "NIFTY IT", ("NIFTY IT",)),
    ("NSE", "FINANCIAL SERVICES", ("NIFTY FIN SERVICE", "NIFTY FINANCIAL SERVICES")),
    ("NSE", "AUTO", ("NIFTY AUTO",)),
    ("NSE", "PHARMA", ("NIFTY PHARMA",)),
    ("NSE", "FMCG", ("NIFTY FMCG",)),
    ("NSE", "METAL", ("NIFTY METAL",)),
    ("NSE", "ENERGY", ("NIFTY ENERGY",)),
    ("NSE", "MIDCAP", ("NIFTY MIDCAP 100", "NIFTY MIDCAP 50")),
    ("NSE", "SMALLCAP", ("NIFTY SMLCAP 100", "NIFTY SMALL 100", "NIFTY SMALLCAP 100")),
)


@dataclass(frozen=True)
class ResolvedSymbol:
    exchange: str
    label: str
    tradingsymbol: str
    role: str  # headline | sector
    instrument_token: int | None
    found: bool


def simulated_catalog() -> list[tuple[str, str]]:
    """Symbols the development provider can emit. Not exchange tokens."""
    rows: list[tuple[str, str]] = []
    for exchange, _label, candidates in (*HEADLINE, *SECTORS):
        rows.append((exchange, candidates[0]))
    return rows


def resolve(available: dict[tuple[str, str], int | None]) -> list[ResolvedSymbol]:
    """`available` maps (exchange, tradingsymbol) to the dump's instrument token."""
    found: list[ResolvedSymbol] = []
    for role, rows in (("headline", HEADLINE), ("sector", SECTORS)):
        for exchange, label, candidates in rows:
            match = next(
                ((exchange, name) for name in candidates if (exchange, name) in available),
                None,
            )
            if match is None:
                found.append(
                    ResolvedSymbol(exchange, label, candidates[0], role, None, False)
                )
                continue
            found.append(
                ResolvedSymbol(
                    exchange,
                    label,
                    match[1],
                    role,
                    available[match],
                    True,
                )
            )
    return found
