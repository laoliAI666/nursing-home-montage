"""Lightweight local telemetry for narration drafting, repair rates, and video timings.

Persisted solely as append-only JSONL under ``.montage/workbench/metrics/`` for
offline performance analysis; intentionally NOT exposed to the workbench UI.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()
METRICS_REL_PATH = Path('metrics') / 'narration-metrics.jsonl'


def metrics_path(data_dir: Path) -> Path:
    return Path(data_dir) / METRICS_REL_PATH


def append_metric(data_dir: Path, record: dict[str, Any]) -> Path | None:
    """Append a single lightweight JSON record; never raise into production flows."""
    try:
        path = metrics_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {'ts': round(time.time(), 3), **record}
        line = json.dumps(payload, ensure_ascii=False, separators=(',', ':')) + '\n'
        with _LOCK:
            with path.open('a', encoding='utf-8') as fh:
                fh.write(line)
        return path
    except Exception:
        return None


def summarize_draft_log(
    draft_log: dict[str, Any] | None,
    *,
    budget: dict[str, Any] | None = None,
    draft_budget: dict[str, Any] | None = None,
    draft_seconds: float | None = None,
) -> dict[str, Any]:
    """Extract compact, UI-free diagnostic metrics from a narration-draft receipt."""
    if not isinstance(draft_log, dict):
        return {}
    facts = draft_log.get('coreFacts') or []
    core_count = sum(1 for f in facts if isinstance(f, dict) and f.get('priority') != 'optional')
    opt_count = sum(1 for f in facts if isinstance(f, dict) and f.get('priority') == 'optional')
    attempts = [a for a in (draft_log.get('attempts') or []) if isinstance(a, dict)]
    first_attempt = attempts[0] if attempts else {}
    first_ret = draft_log.get('firstReturn') if isinstance(draft_log.get('firstReturn'), dict) else {}
    first_issues = list(first_ret.get('issues') or first_attempt.get('issues') or [])
    repairs = int(draft_log.get('repairs') or 0)
    first_pass = bool(first_ret.get('passed')) if 'passed' in first_ret and repairs == 0 and not first_issues else (
        repairs == 0 and not first_issues and bool(attempts)
    )
    out: dict[str, Any] = {
        'outlineCoreCount': core_count,
        'outlineOptionalCount': opt_count,
        'firstDraftUnits': first_attempt.get('units'),
        'firstPass': first_pass,
        'repairCount': repairs,
        'attemptCount': len(attempts),
        'firstDraftIssues': [str(x)[:160] for x in first_issues[:8]],
        'submittedUnits': draft_log.get('submittedUnits') or draft_log.get('textReadyUnits'),
    }
    if isinstance(budget, dict) and 'minUnits' in budget and 'maxUnits' in budget:
        out['targetBudget'] = [budget['minUnits'], budget['maxUnits']]
    if isinstance(draft_budget, dict) and 'minUnits' in draft_budget and 'maxUnits' in draft_budget:
        out['draftBudget'] = [draft_budget['minUnits'], draft_budget['maxUnits']]
    if draft_seconds is not None:
        out['draftSeconds'] = round(max(0.0, float(draft_seconds)), 2)
    return out
