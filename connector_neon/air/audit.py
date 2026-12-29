"""Single universal optional post-writer auditor (replaces 4 competing Evo auditors).

Zero hardcoded NPC names (no Lorenz oath_pilot, no Shamir recognition).
Modes:
- 'off': skipped completely
- 'background': non-blocking audit report logged for the operator
- 'repair': returns violations so the pipeline can run a bounded single-pass patch
"""
from dataclasses import dataclass, field

from ..campaign.schema import CampaignConfig


@dataclass
class AuditResult:
    mode: str
    passed: bool
    issues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {'mode': self.mode, 'passed': self.passed, 'issues': list(self.issues)}


def run_post_audit(
    story_text: str,
    *,
    mode: str,
    state: dict,
    present_actors: list[str],
    campaign: CampaignConfig,
) -> AuditResult:
    """Run deterministic epistemic & campaign-rule checks on generated prose."""
    clean_mode = (mode or 'off').strip().lower()
    if clean_mode == 'off':
        return AuditResult(mode='off', passed=True)

    issues: list[str] = []
    lower_story = (story_text or '').lower()
    present_set = set(present_actors)
    protagonist_id = campaign.protagonist.id

    # Check secret leak guard: if a secret has explicit `leak_markers` and none of its knowers are present
    for item in ((state.get('knowledge') or {}).get('items') or {}).values():
        if not isinstance(item, dict):
            continue
        if str(item.get('visibility') or '') != 'secret':
            continue
        known_by = {str(x) for x in (item.get('known_by') or [])}
        if known_by.intersection(present_set | {protagonist_id}):
            continue
        for marker in item.get('leak_markers') or ():
            m = str(marker).strip().lower()
            if m and m in lower_story:
                issues.append(f'Возможная утечка секрета {item.get("id")}: упомянуто «{marker}».')

    return AuditResult(mode=clean_mode, passed=(len(issues) == 0), issues=issues)
