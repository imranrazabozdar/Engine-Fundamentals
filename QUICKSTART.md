# Quickstart

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
bash run_tests.sh                    # expect 195/195, no API key needed

# NOTE: downloads lose the executable bit. Either use `bash run_tests.sh`
# as above, or restore it once: chmod +x run_tests.sh
```

## Pipelines

```bash
# News -> stored, deduplicated articles
python -m psxwatch.ingest

# News -> driver observations (quantities only)
python -m psxwatch.bridge --dry-run   # inspect before writing
python -m psxwatch.bridge

# PSX announcements -> filing PDFs
python -m psxwatch.announcements

# Filing PDF -> validated line items
python -m psxwatch.extract AGP

# Line items -> ratios + forensics + context + note
python -m psxwatch.report extracted/AGP_*.json

# Annual report -> verified exposures
python -c "from psxwatch.verify import verify_from_report; \
  import json; print(json.dumps(verify_from_report('MLCF_AR2025.pdf','MLCF','Cement'), indent=2))"

# Scenario analysis
python -m psxwatch.scenario "Strait of Hormuz fully reopens"
```

## Seed the exposure matrix once

```python
from psxwatch.exposure import seed
seed()    # 90 exposures across 37 companies — all PRIORS, verify them
```

## Module map

| file | role | LLM? |
|---|---|---|
| `sources.py` | 50 news feeds, 3 tiers | no |
| `ingest.py` | fetch, dedupe, entity prematch | no |
| `analyze.py` | news impact scoring | yes |
| `bridge.py` | article -> driver observations | yes (transcription only) |
| `announcements.py` | PSX filings scraper | no |
| `extract.py` | PDF -> line items | yes (transcription only) |
| `schema.py` | line-item schema + validation | no |
| `ratios.py` | **53 ratios — deterministic** | **never** |
| `forensics.py` | Sloan / Beneish / Altman / Piotroski | **never** |
| `context.py` | history percentiles + peers | no |
| `drivers.py` | 50 external drivers | no |
| `exposure.py` | 90 exposures, transmission | **never** |
| `verify.py` | annual report -> verified exposures | yes (grounded) |
| `report.py` | narrative note | yes (interpretation only) |
| `scenario.py` | counterfactuals + red team | yes |

**The rule throughout:** models transcribe at the input edge and interpret at the
output edge. Every number in between is computed in Python that can be tested.
