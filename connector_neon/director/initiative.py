"""Two-level NPC Initiative engine for Connector Neon.

Replaces Connector_Evo's 3 warring initiative layers with one clean, transparent model:
- Level 1 (Always-on free ensemble background): when >= 2 NPCs are present outside combat/crisis,
  the writer has permission (never a hard script) to show NPCs reacting to each other from their
  `npc_state` and goals.
- Level 2 (Rare, rhythmic spotlight slot): fires ONLY on calm turns when the player is NOT
  directly addressing a specific NPC, after at least `breathing_turns` (default 2) since the
  last initiative slot. Supports `to_protagonist` and `npc_to_npc` dialogue modes.
"""
from dataclasses import dataclass
import re

DEFAULT_BREATHING_TURNS = 2
_DIRECT_Q_RE = re.compile(r'[?]|спрашиваю|говорю|обращаюсь|отвечаю|зову', re.I)


@dataclass
class InitiativeDecision:
    background_ensemble_allowed: bool
    slot_active: bool
    reason: str
    target_mode: str = ''  # 'to_protagonist' | 'npc_to_npc' | ''
    actor_id: str = ''
    actor_name: str = ''
    partner_id: str = ''
    partner_name: str = ''
    hook: dict | None = None
    turns_since_last: int = 99
    breathing_turns: int = DEFAULT_BREATHING_TURNS

    def to_dict(self) -> dict:
        return {
            'background_ensemble_allowed': self.background_ensemble_allowed,
            'slot_active': self.slot_active,
            'reason': self.reason,
            'target_mode': self.target_mode,
            'actor_id': self.actor_id,
            'actor_name': self.actor_name,
            'partner_id': self.partner_id,
            'partner_name': self.partner_name,
            'hook_id': self.hook['id'] if self.hook else '',
            'turns_since_last': self.turns_since_last,
            'breathing_turns': self.breathing_turns,
        }


def _player_directly_addressed(player_action: str, present_actors: list[str], name_map: dict[str, str]) -> str | None:
    text = (player_action or '').lower()
    if not text:
        return None
    if not _DIRECT_Q_RE.search(text):
        return None
    for aid in present_actors:
        name = (name_map.get(aid) or aid).lower()
        stem = name[:5] if len(name) >= 5 else name
        if stem and stem in text:
            return aid
    return None


def decide_initiative(
    *,
    present_actors: list[str],
    name_map: dict[str, str],
    scene_tags: list[str],
    player_action: str,
    eligible_hooks: list[dict],
    turns_since_last: int,
    breathing_turns: int = DEFAULT_BREATHING_TURNS,
    protagonist_id: str = '',
    protagonist_name: str = '',
) -> InitiativeDecision:
    tags = set(scene_tags or ())
    in_crisis = bool(tags & {'combat', 'crisis'})
    bg_allowed = (len(present_actors) >= 2) and not in_crisis

    if in_crisis:
        return InitiativeDecision(
            background_ensemble_allowed=False,
            slot_active=False,
            reason='combat_or_crisis',
            turns_since_last=turns_since_last,
            breathing_turns=breathing_turns,
        )

    addressed = _player_directly_addressed(player_action, present_actors, name_map)
    if addressed is not None:
        return InitiativeDecision(
            background_ensemble_allowed=bg_allowed,
            slot_active=False,
            reason=f'direct_address:{addressed}',
            turns_since_last=turns_since_last,
            breathing_turns=breathing_turns,
        )

    if turns_since_last < breathing_turns:
        return InitiativeDecision(
            background_ensemble_allowed=bg_allowed,
            slot_active=False,
            reason=f'breathing_window:{turns_since_last}/{breathing_turns}',
            turns_since_last=turns_since_last,
            breathing_turns=breathing_turns,
        )

    if not eligible_hooks:
        return InitiativeDecision(
            background_ensemble_allowed=bg_allowed,
            slot_active=False,
            reason='no_eligible_hooks',
            turns_since_last=turns_since_last,
            breathing_turns=breathing_turns,
        )

    top = eligible_hooks[0]
    actor_id = top['actor_id']
    actor_name = top.get('actor_name') or name_map.get(actor_id, actor_id)

    # Respect explicit hook target_ids and invite_private so protagonist-targeted hooks
    # NEVER drift onto an unrelated bystander NPC!
    partner_id = ''
    partner_name = ''
    target_mode = 'to_protagonist'
    targets = [str(t).strip() for t in (top.get('target_ids') or []) if str(t).strip()]
    invite_private = bool(top.get('invite_private', False))
    present_set = set(present_actors)

    if targets:
        npc_targets = [t for t in targets if t in present_set and t != actor_id and t != protagonist_id]
        if npc_targets and not invite_private and 'private' not in tags:
            partner_id = npc_targets[0]
            partner_name = name_map.get(partner_id, partner_id)
            target_mode = 'npc_to_npc'
    elif len(present_actors) >= 2 and not invite_private and 'private' not in tags and top.get('kind') != 'support':
        hook_blob = (str(top.get('title') or '') + ' ' + str(top.get('text') or '')).lower()
        p_stem = protagonist_name.strip().lower()[:4] if len(protagonist_name.strip()) >= 4 else protagonist_name.strip().lower()
        mentions_protagonist = bool(p_stem and p_stem in hook_blob)
        if not mentions_protagonist:
            others = [a for a in present_actors if a != actor_id]
            if others:
                partner_id = others[0]
                partner_name = name_map.get(partner_id, partner_id)
                target_mode = 'npc_to_npc'

    return InitiativeDecision(
        background_ensemble_allowed=bg_allowed,
        slot_active=True,
        reason='slot_granted',
        target_mode=target_mode,
        actor_id=actor_id,
        actor_name=actor_name,
        partner_id=partner_id,
        partner_name=partner_name,
        hook=top,
        turns_since_last=turns_since_last,
        breathing_turns=breathing_turns,
    )
