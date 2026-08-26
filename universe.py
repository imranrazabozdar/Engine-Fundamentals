"""
PSX company universe.

The alias table is the single most important — and most under-estimated — part of
this whole system. Bad entity matching produces confident nonsense downstream.

Rules encoded here:
  - `aliases`  : strings matched case-insensitively on word boundaries.
  - `strict`   : if True, the bare ticker is NOT used as a match token because it
                 collides with ordinary English or other entities.
                 (e.g. "GO", "PSX" itself, "POL", "HUBC" is fine but "GO" is not)
  - `sector`   : used to route scenario analysis and to sanity-check LLM output.
  - `profile`  : one-line business description injected into the LLM prompt so the
                 model reasons about the actual business, not the ticker string.

Extend this. A serious build covers 100+ names; this is the energy/adjacent core
plus enough of the index to be useful.
"""

from dataclasses import dataclass, field


@dataclass
class Company:
    ticker: str
    name: str
    sector: str
    profile: str
    aliases: list[str] = field(default_factory=list)
    strict: bool = False  # True => don't match on the bare ticker


UNIVERSE: list[Company] = [
    # ---------------------------------------------------------------- Refining
    Company(
        "ATRL", "Attock Refinery Limited", "Refining",
        "Mid-size refinery in Rawalpindi processing mainly local crude. Part of "
        "the Attock Group (with APL, POL, NRL exposure). Sensitive to refinery "
        "policy, deemed duty, and crude sourcing terms.",
        ["Attock Refinery", "ARL"],
    ),
    Company(
        "NRL", "National Refinery Limited", "Refining",
        "Refinery and lube base oil producer in Karachi, majority owned by "
        "Attock Group. Lube segment gives it a margin stream refiners lack.",
        ["National Refinery"],
    ),
    Company(
        "PRL", "Pakistan Refinery Limited", "Refining",
        "Karachi refinery undergoing a major upgrade project. Owns and operates "
        "the Keamari-area infrastructure; PSO is a large shareholder.",
        ["Pakistan Refinery"],
    ),
    Company(
        "CNERGY", "Cnergyico Pk Limited", "Refining/Terminals",
        "Refinery at Hub, Balochistan. Operates Pakistan's only Single Point "
        "Mooring (SPM) deepwater buoy capable of taking VLCCs, plus the largest "
        "liquid storage tank farm in the country. Also runs a retail OMC arm. "
        "Directly leveraged to import volumes, storage demand and terminal fees.",
        ["Cnergyico", "Byco", "Bosicor", "Cnergyico Pk"],
    ),

    # ------------------------------------------------------- Oil marketing
    Company(
        "PSO", "Pakistan State Oil", "OMC",
        "Largest oil marketing company and largest owner of product storage in "
        "Pakistan. State-controlled. Earnings dominated by inventory gains and "
        "losses, FX on import payables, and a very large circular-debt "
        "receivable from power sector counterparties.",
        ["Pakistan State Oil", "PSO Company"],
    ),
    Company(
        "APL", "Attock Petroleum Limited", "OMC",
        "Mid-size OMC in the Attock Group. Cleaner balance sheet and far less "
        "circular-debt exposure than PSO; historically trades at a premium for "
        "that reason.",
        ["Attock Petroleum"],
    ),
    Company(
        "WAFI", "Wafi Energy Pakistan", "OMC",
        "Formerly Shell Pakistan; acquired by Saudi-based Wafi Energy. "
        "Retail fuel and lubricants network with significant tankage.",
        ["Wafi Energy", "Shell Pakistan", "WEPL"],
    ),
    Company(
        "HTL", "Hi-Tech Lubricants Limited", "OMC/Lubricants",
        "Lubricant blender and marketer that has expanded into retail fuel "
        "under the HTL brand. Smaller, storage-constrained.",
        ["Hi-Tech Lubricants", "Hi Tech Lubricants"],
    ),

    # ------------------------------------------------------------ Upstream E&P
    Company(
        "OGDC", "Oil & Gas Development Company", "E&P",
        "Largest domestic E&P, majority state-owned. Roughly half of Pakistan's "
        "local oil output. Earnings track international crude and administered "
        "wellhead gas pricing. A large circular-debt creditor.",
        ["Oil and Gas Development", "Oil & Gas Development", "OGDCL"],
    ),
    Company(
        "PPL", "Pakistan Petroleum Limited", "E&P",
        "Second-largest E&P; gas-weighted with the Sui field as a cornerstone "
        "asset. Also a large circular-debt creditor.",
        ["Pakistan Petroleum"],
    ),
    Company(
        "POL", "Pakistan Oilfields Limited", "E&P",
        "Smaller, oil-weighted E&P in the Attock Group. High dividend payout.",
        ["Pakistan Oilfields"],
        strict=True,  # "POL" collides with 'petroleum, oil and lubricants'
    ),
    Company(
        "MARI", "Mari Energies Limited", "E&P",
        "Gas-weighted E&P anchored on the Mari field; supplies fertiliser "
        "feedstock. Historically insulated from circular debt by its pricing "
        "formula.",
        ["Mari Petroleum", "Mari Energies"],
    ),

    # ------------------------------------------------------ Gas / midstream
    Company(
        "SNGP", "Sui Northern Gas Pipelines", "Gas utility",
        "Gas transmission and distribution utility for Punjab and KP. Handles "
        "RLNG in its network. Regulated return, chronic UFG and circular-debt "
        "issues; subject to proposed Sui-company restructuring.",
        ["Sui Northern", "SNGPL"],
    ),
    Company(
        "SSGC", "Sui Southern Gas Company", "Gas utility",
        "Gas utility for Sindh and Balochistan; operates LNG-linked network "
        "infrastructure near the import terminals at Port Qasim.",
        ["Sui Southern", "SSGCL"],
    ),
    Company(
        "PIBTL", "Pakistan International Bulk Terminal", "Ports/Terminals",
        "Bulk cargo terminal at Port Qasim, currently coal-focused. Relevant to "
        "port infrastructure themes but NOT a liquid petroleum terminal — do "
        "not treat oil-storage news as a direct read-through.",
        ["Pakistan International Bulk Terminal"],
    ),
    Company(
        "ENGROH", "Engro Holdings", "Conglomerate/LNG",
        "Holding company with an LNG import terminal interest at Port Qasim "
        "(Engro Elengy), plus fertiliser and telecom infrastructure stakes.",
        ["Engro Holdings", "Engro Corporation", "Engro Corp", "Elengy"],
    ),
    Company(
        "HUBC", "Hub Power Company", "Power",
        "Largest IPP. Fuel-cost pass-through structure; oil-fired legacy plant "
        "at Hub plus coal and equity stakes. Circular debt is the key variable.",
        ["Hub Power", "HUBCO"],
    ),
]

# ---------------------------------------------------------------------------

BY_TICKER = {c.ticker: c for c in UNIVERSE}


def match_tokens(c: Company) -> list[str]:
    """Strings we are willing to word-boundary match on for this company."""
    toks = list(c.aliases) + [c.name]
    if not c.strict:
        toks.append(c.ticker)
    # de-dup, longest first so 'Pakistan State Oil' wins over 'PSO'
    seen, out = set(), []
    for t in sorted(toks, key=len, reverse=True):
        k = t.lower()
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out


def profile_block(tickers: list[str]) -> str:
    """Formatted business profiles for injection into an LLM prompt."""
    lines = []
    for t in tickers:
        c = BY_TICKER.get(t)
        if c:
            lines.append(f"- {c.ticker} ({c.name}, {c.sector}): {c.profile}")
    return "\n".join(lines)
