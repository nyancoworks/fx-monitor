"""Fixed entry assumptions for private research on the existing saved snapshots."""

from .murphy_profile import TIMEFRAMES

RESEARCH_RULES = ('new_lower_alignment_v1', 'correction_background_support_v1')


def candidates(row, previous_alignment):
    """Use completed observations already present in the official assessment."""
    direction = row['direction']
    pair_slot = row['pair'] + '/' + row['strategy']
    frames = row.get('murphy_inputs', {})
    higher, background, base, setup, timing = TIMEFRAMES[row['strategy']]
    ready = row['ready_to_consider']
    alignment = (
        None if row['assessment'] == 'evaluation_pending' else
        any(frames.get(tf, {}).get('direction') == direction for tf in (setup, timing))
        if direction else False
    )
    prior = previous_alignment.get(pair_slot)
    newly_aligned = alignment is True and prior is not None and (
        prior['aligned'] is False or (prior['aligned'] is True and prior['direction'] != direction))
    previous_alignment[pair_slot] = {'direction': direction, 'aligned': alignment}
    correction = frames.get(base, {}).get('sb_phase') == 'correction'
    supported = any(frames.get(tf, {}).get('direction') == direction for tf in (higher, background))

    for rule, allowed in zip(RESEARCH_RULES, (newly_aligned, not correction or supported)):
        comparison = dict(row, method_version=rule)
        if ready and not allowed:
            comparison.update(ready_to_consider=False,
                              price_plan=dict(row["price_plan"], status='waiting'))
        yield rule, comparison
