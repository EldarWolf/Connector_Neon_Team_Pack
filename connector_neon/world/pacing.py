"""Campaign Contract (difficulty/lethality/wounds) and Storyteller Ego (pacing sliders)."""

DEFAULT_CONTRACT = {
    'lethality': 'grounded',      # forgiving | grounded | harsh
    'wounds': 'persistent',       # light | persistent | severe
    'npc_resistance': 'realistic', # cooperative | realistic | stubborn
    'warnings': 'fair',           # generous | fair | minimal
    'death_rule': 'telegraphed',  # plot_armor | telegraphed | open
}

DEFAULT_EGO = {
    'downtime': 5,   # 1..10: space for calm life & banter
    'pressure': 5,   # 1..10: external plot pressure
    'chaos': 4,      # 1..10: unexpected complications
    'focus': 6,      # 1..10: stick closely to active arcs
    'rumors': 5,     # 1..10: background world chatter
}


def normalize_contract(raw: dict | None) -> dict:
    d = dict(DEFAULT_CONTRACT)
    if isinstance(raw, dict):
        for k in DEFAULT_CONTRACT:
            if raw.get(k):
                d[k] = str(raw[k]).strip()
    return d


def normalize_ego(raw: dict | None) -> dict:
    d = dict(DEFAULT_EGO)
    if isinstance(raw, dict):
        for k in DEFAULT_EGO:
            if k in raw and raw[k] is not None:
                try:
                    d[k] = max(1, min(10, int(raw[k])))
                except (ValueError, TypeError):
                    pass
    return d


def render_pacing_block(contract_raw: dict | None, ego_raw: dict | None) -> str:
    c = normalize_contract(contract_raw)
    e = normalize_ego(ego_raw)
    return (
        '[КОНТРАКТ И ТЕМП КАМПАНИИ]\n'
        f"- Сложность: летальность={c['lethality']}, раны={c['wounds']}, "
        f"сопротивление NPC={c['npc_resistance']}, предупреждения={c['warnings']}, смерть={c['death_rule']}.\n"
        f"- Эго рассказчика (1–10): быт/паузы={e['downtime']}, давление сюжета={e['pressure']}, "
        f"неожиданности={e['chaos']}, фокус на арках={e['focus']}, слухи мира={e['rumors']}."
    )
