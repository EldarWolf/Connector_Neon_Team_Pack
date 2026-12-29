"""Scene roster observation with place-scoped manual corrections (+ вручную / − убран).

When AIR moves to a different `place_key`, stale manual corrections automatically clear
so the roster always stays true to the game's live location header.
"""
from dataclasses import dataclass, field


@dataclass
class ResolvedSceneRoster:
    place_key: str
    in_game: list[str] = field(default_factory=list)
    manual_added: list[str] = field(default_factory=list)
    manual_removed: list[str] = field(default_factory=list)
    effective: list[str] = field(default_factory=list)
    unmatched_names: list[str] = field(default_factory=list)
    corrections_active: bool = False

    def to_dict(self) -> dict:
        return {
            'place_key': self.place_key,
            'in_game': list(self.in_game),
            'manual_added': list(self.manual_added),
            'manual_removed': list(self.manual_removed),
            'effective': list(self.effective),
            'unmatched_names': list(self.unmatched_names),
            'corrections_active': self.corrections_active,
        }


def resolve_scene_roster(
    *,
    place_key: str,
    observed_actors: list[str],
    state: dict,
    unmatched_names: list[str] | None = None,
) -> ResolvedSceneRoster:
    """Combine live AIR observed actors with place-scoped manual overrides."""
    scene = state.get('scene') if isinstance(state.get('scene'), dict) else {}
    corr = scene.get('corrections') if isinstance(scene.get('corrections'), dict) else {}
    corr_place = str(corr.get('place_key') or '').strip()

    # Manual corrections apply ONLY when AIR is still at the same place_key (or no place_key observed)
    active = bool(corr_place and (not place_key or corr_place == place_key))
    added = [str(x).strip() for x in (corr.get('added') or []) if str(x).strip()] if active else []
    removed = [str(x).strip() for x in (corr.get('removed') or []) if str(x).strip()] if active else []

    removed_set = set(removed)
    effective: list[str] = []
    for aid in observed_actors:
        if aid not in removed_set and aid not in effective:
            effective.append(aid)
    for aid in added:
        if aid not in removed_set and aid not in effective:
            effective.append(aid)

    return ResolvedSceneRoster(
        place_key=place_key,
        in_game=list(observed_actors),
        manual_added=added,
        manual_removed=removed,
        effective=effective,
        unmatched_names=list(unmatched_names or []),
        corrections_active=bool(active and (added or removed)),
    )


def set_scene_corrections(
    state: dict,
    *,
    place_key: str,
    added: list[str],
    removed: list[str],
    location_path: str = '',
) -> dict:
    """Persist place-scoped manual roster/location corrections on memory_state."""
    scene = state.setdefault('scene', {})
    clean_added = [str(x).strip() for x in added if str(x).strip()]
    clean_removed = [str(x).strip() for x in removed if str(x).strip() and str(x).strip() not in set(clean_added)]
    scene['corrections'] = {
        'place_key': place_key,
        'added': clean_added,
        'removed': clean_removed,
        'location_path': location_path.strip(),
    }
    if location_path.strip():
        scene['location'] = location_path.strip()
    return scene['corrections']


def clear_scene_corrections(state: dict) -> None:
    """Reset manual scene overrides ('Как в игре')."""
    scene = state.setdefault('scene', {})
    scene['corrections'] = {}
