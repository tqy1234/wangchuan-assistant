"""Assemble frozen, evidence-bound match proposals from saved BP timelines (no truth writes)."""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
from collections import Counter
import copy
import hashlib
import io
import json
import os
import time

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
os.environ.setdefault('OMP_NUM_THREADS', '1')
from PIL import Image
from build_capture_candidates import digest, fingerprint, read
from wangchuan.bp_frame_layout import completed_bp_boxes
from wangchuan.match_grading import joint_candidates, source_path

VERSION = 'assembled_match_v3'
BAN_PORTRAITS = {'left': (.167, .04, .211, .142), 'right': (.792, .04, .836, .142)}
BAN_MARKERS = {'left': (.191, .080, .214, .113), 'right': (.815, .080, .838, .113)}
OPPONENT_LABEL = (.752, .006, .785, .132)


def pixels(box, size):
    return [round(value * size[i % 2]) for i, value in enumerate(box)]


def candidate(item):
    return next((c for c in item['candidates'] if c['character_id'] == item.get('joint_proposed_character_id') and c.get('geometry_supported')), None)


def person(item, reason='identity_unresolved'):
    choice = candidate(item)
    return dict(character_id=choice['character_id'] if choice else None,
                name=choice['character_name'] if choice else None,
                status='proposed' if choice else 'unknown', missing_reason=None if choice else reason,
                source=dict(item_id=item['item_id'], frame_id=item['frame_id'], sha256=item['source_sha256'],
                            role=item['role'], screen_side=item['screen_side'], slot_index=item['slot_index'],
                            bbox_px=item['bbox_px'], crop_sha256=item['crop_sha256']),
                geometry_score=choice['geometry_score'] if choice else None,
                suggestion=item['candidates'][0]['character_name'] if item['candidates'] and not choice else None)


def missing(reason):
    return dict(name=None, character_id=None, status='unknown', missing_reason=reason, source=None)


def infer_right_picks(snapshots, final_ids):
    """Only isolated additions between unoccluded reveal states propose an order.

    Left art is preselection and never enters this function. Multiple additions
    leave corresponding turns unknown, rather than sorting screen positions.
    """
    picks = [dict(pick_no=i+1, order_status='unknown', **missing('lock_sequence_not_observed')) for i in range(5)]
    previous = None
    previous_snapshot_id = None
    for snapshot in snapshots:
        if not snapshot['usable']:
            continue
        people = snapshot['people']
        current = {p['character_id']: p for p in people if p.get('character_id')}
        if len(current) != snapshot['revealed_count'] or len(current) > 5:
            continue
        if previous is None:
            if current:
                for i in range(len(current)):
                    picks[i]['missing_reason'] = 'capture_started_after_reveal'
                    picks[i]['order_candidates'] = [dict(copy.deepcopy(p), possible_pick_nos=list(range(1,len(current)+1))) for p in current.values()]
            previous = current
            previous_snapshot_id = snapshot["frame_id"]
            continue
        if not set(previous).issubset(current):
            # A replacement, rearrangement or recognition inconsistency is not a pick event.
            continue
        added = set(current) - set(previous)
        if len(added) == 1:
            cid = next(iter(added))
            n = len(current)
            if 1 <= n <= 5 and (not final_ids or cid in final_ids):
                picks[n-1] = dict(copy.deepcopy(current[cid]), pick_no=n,
                                  order_status='proposed', order_basis='single_reveal_between_clear_snapshots',
                                  previous_frame_id=previous_snapshot_id, requires_review=True)
        elif len(added) > 1:
            for n in range(len(previous), len(current)):
                picks[n]['missing_reason'] = 'multiple_reveals_between_saved_frames'
                picks[n]['order_candidates'] = [dict(copy.deepcopy(current[cid]), possible_pick_nos=list(range(len(previous)+1,len(current)+1))) for cid in sorted(added)]
        previous = current
        previous_snapshot_id = snapshot["frame_id"]
    return picks


def reveal_snapshot(items, frame_id, sequence, final_ids):
    """A geometric match on the colored text of a black silhouette is not a reveal."""
    visible = [i for i in items if i.get('color_fraction', 0) >= .13]
    people = [person(i) for i in visible if candidate(i)]
    usable = all(candidate(i) and candidate(i)['character_id'] in final_ids for i in visible)
    # A low-color match to an actual final character might be real pale artwork.
    # Treat this as ambiguous, rather than counting it as an empty slot and
    # shifting every later turn to the wrong number.
    if any(i.get('color_fraction',0)<.13 and candidate(i) and
           candidate(i)['character_id'] in final_ids for i in items):
        usable = False
    return dict(frame_id=frame_id, sequence=sequence, people=people,
                revealed_count=len(visible), usable=usable)


def build_pick_proposals(packet):
    """Reassemble only pick proposals; preserve the frozen roster and all human state."""
    records = []
    sources = {f['frame_id']: f for f in packet['sources']}
    groups = {}
    for item in packet['items']:
        if item['role'] == 'bp_process' and item['screen_side'] == 'right':
            groups.setdefault((item['match_id'], item['frame_id']), []).append(item)
    for record in packet['records']:
        final = record['teams']['right']['final_lineup']
        final_ids = {p['character_id'] for p in final if p.get('character_id')}
        snapshots = [reveal_snapshot(groups[(record['match_id'], fid)], fid, sources[fid]['sequence'], final_ids)
                     for fid in record['process_frames'] if (record['match_id'], fid) in groups]
        snapshots.sort(key=lambda s:s['sequence'])
        picks = infer_right_picks(snapshots, final_ids)
        # Four individually evidenced turns and one remaining final identity determine
        # the remaining turn. No screen position or unordered group gets sorted.
        known = [p for p in picks if p.get('character_id')]
        holes = [i for i,p in enumerate(picks) if not p.get('character_id')]
        extras = [p for p in final if p.get('character_id') not in {q['character_id'] for q in known}]
        if len(known)==4 and len({p['character_id'] for p in known})==4 and len(final_ids)==5 and len(holes)==len(extras)==1:
            n = holes[0]
            picks[n] = dict(copy.deepcopy(extras[0]), pick_no=n+1, order_status='proposed',
                            order_basis='sole_remaining_final_identity', requires_review=True,
                            supporting_pick_nos=[p['pick_no'] for p in known])
        records.append(dict(match_id=record['match_id'], teams={
            'left':dict(picks=copy.deepcopy(record['teams']['left']['picks'])),
            'right':dict(picks=picks)}, snapshots=snapshots))
    result = dict(kind='match-pick-proposals', version='visible-reveal-v1',
                  record_fingerprint=packet['fingerprint'], records=records)
    result['fingerprint'] = fingerprint(result)
    return result


def assemble_lineups(main_items, versus_items, adjustment_items):
    base_role = 'bp' if main_items else 'versus'
    base = main_items or versus_items
    teams = {side: [missing('lineup_source_missing') for _ in range(5)] for side in ('left', 'right')}
    for item in base:
        teams[item['screen_side']][item['slot_index']-1] = person(item)
    notes = []
    if main_items and versus_items:
        ids = lambda rows: {p['character_id'] for p in rows if p.get('character_id')}
        vs = {s: [person(i) for i in versus_items if i['screen_side'] == s] for s in teams}
        direct = len(ids(teams['left']) & ids(vs['left'])) + len(ids(teams['right']) & ids(vs['right']))
        swapped = len(ids(teams['left']) & ids(vs['right'])) + len(ids(teams['right']) & ids(vs['left']))
        if max(direct, swapped) >= 3 and abs(direct-swapped) >= 2:
            for side in teams:
                other = side if direct > swapped else ('right' if side == 'left' else 'left')
                extras = [p for p in vs[other] if p['character_id'] and p['character_id'] not in ids(teams[side])]
                holes = [i for i, p in enumerate(teams[side]) if not p['name']]
                if len(extras) == len(holes):
                    for i, p in zip(holes, extras):
                        teams[side][i] = dict(p, identity_basis='aligned_final_versus_roster',
                                             placement='roster_set_completion_not_pick_order')
        else:
            notes.append('BP 与对决的阵营对应证据不足，未按同槽位自动补齐')
    if adjustment_items and main_items:
        existing = {p['character_id'] for p in teams['right'] if p.get('character_id')}
        extra = {}
        for item in adjustment_items:
            p = person(item)
            if p['character_id'] and p['character_id'] not in existing:
                extra[p['character_id']] = p
        holes = [i for i, p in enumerate(teams['right']) if not p['name']]
        if len(holes) == len(extra) == 1:
            teams['right'][holes[0]] = dict(next(iter(extra.values())), identity_basis='opponent_strip_completion')
    for side, rows in teams.items():
        duplicate = {cid for cid, count in Counter(p['character_id'] for p in rows if p.get('character_id')).items() if count > 1}
        for i, p in enumerate(rows):
            if p.get('character_id') in duplicate:
                rows[i] = dict(p, name=None, character_id=None, status='conflict', missing_reason='duplicate_identity')
    return teams, base_role, notes


def verify(packet, folder, data_dir):
    payload = {k: v for k, v in packet.items() if k not in ('fingerprint', 'elapsed_seconds')}
    if fingerprint(payload) != packet.get('fingerprint'):
        raise ValueError('match records fingerprint mismatch')
    for f in packet['sources']:
        if digest(source_path(data_dir, f['relative_path'])) != f['sha256']:
            raise ValueError('match records source SHA256 mismatch')
    for item in packet['items']:
        if digest(source_path(folder, item['crop_path'])) != item['crop_sha256']:
            raise ValueError('match records crop SHA256 mismatch')


def build(proposal_dir, identity_path, review_path, index_path):
    import cv2
    import numpy as np
    from wangchuan.wiki_vector_index import load_index, read_wiki_assets
    from wangchuan.wiki_vector_match import WikiMatcher
    start = time.monotonic()
    data = proposal_dir.parent.parent
    manifest = read(proposal_dir/'manifest.json')
    directories = [p for p in (proposal_dir/'assemblies').iterdir() if p.is_dir()]
    if len(directories) != 1:
        raise ValueError('expected one frozen assembly')
    assembly = read(directories[0]/'matches.json')
    frame_rows = [json.loads(s) for s in (directories[0]/'frames.jsonl').read_text().splitlines()]
    frame_map = {f['frame_id']: f for f in frame_rows}
    review = read(review_path)
    identity = read(identity_path)
    if (review['manifest_fingerprint'], review['assembly_fingerprint']) != (manifest['fingerprint'], assembly['fingerprint']):
        raise ValueError('human review batch mismatch')
    metadata = read(index_path)
    assets, _ = read_wiki_assets(data)
    if {(a['asset_id'], a['sha256'], a['character_id']) for a in assets} != {
            (a['asset_id'], a['sha256'], a['character_id']) for a in metadata['assets']}:
        raise ValueError('wiki identities differ from frozen index')
    from build_capture_candidates import verify_packet
    verify_packet(identity, identity_path.parent, data)
    inputs = dict(version=VERSION, manifest=manifest['fingerprint'], assembly=assembly['fingerprint'],
                  identities=identity['fingerprint'], review_sha256=digest(review_path), index_sha256=digest(index_path),
                  script_sha256=digest(__file__), ban_portraits=BAN_PORTRAITS, ban_markers=BAN_MARKERS)
    folder = proposal_dir/'match-records'/fingerprint(inputs)[:20]
    frozen = folder/'records.json'
    if frozen.exists():
        packet = read(frozen)
        verify(packet, folder, data)
        return frozen, packet
    folder.mkdir(parents=True, exist_ok=True)
    (folder/'crops').mkdir(exist_ok=True)
    cv2.setNumThreads(1)
    matcher = WikiMatcher(load_index(data, metadata))
    cache = {i['crop_sha256']: dict(candidates=i['candidates'], decision=i.get('decision'),
             proposed_character_id=i.get('proposed_character_id')) for i in identity['items'] if i.get('crop_sha256')}
    # Reuse only verified pixel-identical queries against the exact same wiki index.
    # The event/roster assembly is always recomputed under this script version.
    for old_path in sorted((proposal_dir/'match-records').glob('*/records.json')):
        old = read(old_path)
        if (old.get('inputs',{}).get('index_sha256'), old.get('inputs',{}).get('identities')) != (
                inputs['index_sha256'], inputs['identities']):
            continue
        verify(old, old_path.parent, data)
        for item in old['items']:
            cache.setdefault(item['crop_sha256'], dict(candidates=item['candidates'],
                decision=item.get('decision'), proposed_character_id=item.get('proposed_character_id')))
    items, sources, records = [], {}, []
    existing = {(i['match_id'], i['role']): [] for i in identity['items']}
    for item in identity['items']:
        existing[(item['match_id'], item['role'])].append(item)

    def query(image, frame, role, side, number, box):
        crop = image.crop(box)
        stream = io.BytesIO();crop.save(stream, 'PNG');raw = stream.getvalue()
        sha = hashlib.sha256(raw).hexdigest();path = 'crops/'+sha+'.png'
        (folder/path).write_bytes(raw)
        if sha not in cache:
            cache[sha] = matcher.match(crop, candidate_count=5)
        hsv = np.asarray(crop.convert('HSV'))
        colorful = float(np.mean((hsv[..., 1] > 45) & (hsv[..., 2] > 70)))
        crop.close()
        result = copy.deepcopy(cache[sha])
        item = dict(item_id=f"record:{frame['frame_id']}:{role}:{side}:{number}",
                    frame_id=frame['frame_id'], source_sha256=frame['sha256'], role=role,
                    screen_side=side, slot_index=number, sequence=frame['sequence'], bbox_px=box,
                    crop_path=path, crop_sha256=sha, color_fraction=round(colorful, 5), **result)
        supported = next((c for c in item['candidates'] if c.get('geometry_supported')), None)
        item['joint_proposed_character_id'] = supported['character_id'] if supported else None
        items.append(item);sources[frame['frame_id']] = {k:frame[k] for k in ('frame_id','session_id','sequence','sha256','relative_path')}
        return item

    # A manually inspected glyph is a layout reference, not a character identity label.
    calibration = next(f for f in frame_rows if f['session_id'].startswith('107298cb') and f['sequence']==11)
    with Image.open(source_path(data, calibration['relative_path'])) as image:
        templates = {side: np.asarray(image.crop(pixels(box, image.size)).convert('L').resize((32,32)), dtype=float)
                     for side, box in BAN_MARKERS.items()}
    opponent_templates = []
    for sid, seq in (('f1b07cba',31),('91c49d42',58)):
        reference = next(f for f in frame_rows if f['session_id'].startswith(sid) and f['sequence']==seq)
        with Image.open(source_path(data, reference['relative_path'])) as image:
            opponent_templates.append(np.asarray(image.crop(pixels(OPPONENT_LABEL,image.size)).convert('L').resize((32,96)),dtype=float))

    def opponent_label_score(image):
        a=np.asarray(image.crop(pixels(OPPONENT_LABEL,image.size)).convert('L').resize((32,96)),dtype=float)
        a=a-a.mean()
        return max(float((a*(b-b.mean())).sum()/max(1.,np.linalg.norm(a)*np.linalg.norm(b-b.mean()))) for b in opponent_templates)

    def marker_score(image, side):
        a = np.asarray(image.crop(pixels(BAN_MARKERS[side], image.size)).convert('L').resize((32,32)), dtype=float)
        b = templates[side];a=a-a.mean();b=b-b.mean()
        return float((a*b).sum()/max(1., np.linalg.norm(a)*np.linalg.norm(b)))

    for number, m in enumerate(assembly['matches'], 1):
        rows = sorted([f for f in frame_rows if f['session_id']==m['session_id'] and m['first_sequence']<=f['sequence']<=m['last_sequence']], key=lambda f:f['sequence'])
        snapshots, ban_items, adjustment_items, process_items = [], {'left':[], 'right':[]}, [], []
        for frame in rows:
            human = review['frames'].get(frame['frame_id'], {})
            page = human.get('page_type') if human.get('status')=='confirmed' else frame['page_proposal']
            if page != 'bp':
                continue
            with Image.open(source_path(data, frame['relative_path'])) as image:
                if digest(source_path(data, frame['relative_path'])) != frame['sha256']:
                    raise ValueError('process source SHA256 mismatch')
                rgb = np.asarray(image.resize((160,90)).convert('RGB'))
                patch = rgb[2:14,40:100].astype(float)
                red = float(np.mean((patch[...,0]>patch[...,1]*1.5)&(patch[...,0]>patch[...,2]*1.3)))
                subtype = frame.get('subtype')
                if red > .65:
                    # Red ordinary team editors are not opponent lineup evidence.
                    label_score=opponent_label_score(image)
                    if label_score < .65:
                        continue
                    for i in range(5):
                        box = (.786+.0395*i,.027,.821+.0395*i,.104)
                        item=query(image,frame,'adjust_opponent','right',i+1,pixels(box,image.size))
                        item.update(match_id=m['match_id'],opponent_label_ncc=round(label_score,6));adjustment_items.append(item)
                    continue
                if subtype == 'ban':
                    sources[frame['frame_id']] = {k:frame[k] for k in ('frame_id','session_id','sequence','sha256','relative_path')}
                    continue
                try:
                    boxes=completed_bp_boxes(*image.size)
                except ValueError:
                    continue
                team=[]
                for i, box in enumerate(boxes):
                    item=query(image,frame,'bp_process','left' if i<5 else 'right',i%5+1,box['bbox_px'])
                    item['match_id']=m['match_id'];team.append(item)
                for side in ('left','right'):
                    group=[i for i in team if i['screen_side']==side]
                    joint=joint_candidates(group)
                    for item in group:item['joint_proposed_character_id']=joint[item['item_id']]
                    score=marker_score(image,side)
                    if score >= .65:
                        item=query(image,frame,'ban_icon',side,1,pixels(BAN_PORTRAITS[side],image.size))
                        item.update(match_id=m['match_id'], marker_ncc=round(score,6), action_by='unknown')
                        ban_items[side].append(item)
                process_items.extend(team)
                right=[i for i in team if i['screen_side']=='right']
                people=[person(i) for i in right if candidate(i)]
                # Colored art without matching evidence is unresolved, never an empty slot.
                unresolved=[i for i in right if not candidate(i) and i['color_fraction']>.13]
                snapshots.append(dict(frame_id=frame['frame_id'],sequence=frame['sequence'],
                                      people=people,revealed_count=len(people),usable=not unresolved,
                                      previous_frame_id=snapshots[-1]['frame_id'] if snapshots else None))
        main = existing.get((m['match_id'],'bp'),[])
        versus = existing.get((m['match_id'],'versus'),[])
        # Re-freeze final sources into this packet, preserving result and exact crop bytes.
        final_sources={}
        for role, original in (('bp',main),('versus',versus)):
            final_sources[role]=[]
            for item in original:
                f=frame_map[item['frame_id']]
                with Image.open(source_path(data,f['relative_path'])) as image:
                    new=query(image,f,role,item['screen_side'],item['slot_index'],item['bbox_px'])
                new.update(match_id=m['match_id'],joint_proposed_character_id=item.get('joint_proposed_character_id'))
                final_sources[role].append(new)
        teams,base_role,notes=assemble_lineups(final_sources['bp'],final_sources['versus'],adjustment_items)
        bans={}
        for side in ('left','right'):
            pool=ban_items[side]
            votes=Counter(candidate(i)['character_id'] for i in pool if candidate(i))
            if votes:
                cid=votes.most_common(1)[0][0]
                chosen=max((i for i in pool if candidate(i) and candidate(i)['character_id']==cid),key=lambda i:candidate(i)['geometry_score'])
                bans[side]=[dict(person(chosen),action_by='unknown',location=side+'_header',basis='visible_ban_glyph')]
            elif pool:
                chosen=max(pool,key=lambda i:i['marker_ncc'])
                bans[side]=[dict(person(chosen,'ban_portrait_unresolved'),action_by='unknown',location=side+'_header',basis='visible_ban_glyph')]
            else:
                bans[side]=[dict(missing('locked_ban_marker_not_captured'),action_by='unknown')]
        right_picks=infer_right_picks(snapshots,{p['character_id'] for p in teams['right'] if p.get('character_id')}) if base_role=='bp' else [dict(pick_no=i+1,order_status='unknown',**missing('bp_process_not_captured')) for i in range(5)]
        left_picks=[dict(pick_no=i+1,order_status='unknown',**missing('own_preselection_is_not_lock_order')) for i in range(5)]
        human_battle=[f for f in rows if review['frames'].get(f['frame_id'],{}).get('page_type')=='battle' and review['frames'].get(f['frame_id'],{}).get('should_capture')=='yes']
        battle=human_battle[0] if human_battle else None
        result=dict(value=m.get('result_proposal'),source=m['evidence'].get('result'),status='proposed' if m.get('result_proposal') else 'unknown',missing_reason=None if m.get('result_proposal') else 'result_not_confirmed')
        record=dict(match_id=m['match_id'],session_id=m['session_id'],first_sequence=m['first_sequence'],last_sequence=m['last_sequence'],
                    mode=m.get('mode_proposal','unknown'),our_side='unknown',lineup_coordinate_basis=base_role,
                    teams={side:dict(final_lineup=teams[side],bans=bans[side],picks=left_picks if side=='left' else right_picks) for side in ('left','right')},
                    battle=dict(frame_id=battle['frame_id'],sha256=battle['sha256'],sequence=battle['sequence']) if battle else m['evidence'].get('battle'),
                    result=result,notes=notes+['我方预选立绘不能证明选择手次；对应顺序等待人工核对','禁用头像按画面侧记录，不猜测禁用执行方'],
                    process_frames=[s['frame_id'] for s in snapshots],automatic_confirmation=False)
        record['fingerprint']=fingerprint(record);records.append(record)
        print(f'{number}/{len(assembly["matches"])} {m["match_id"]}: assembled, {len(snapshots)} process frames',flush=True)
    # One canonical item per id, even when a main image was also used in its timeline.
    packet=dict(kind='assembled-match-records',schema_version=3,inputs=inputs,
                sources=list(sources.values()),items=list({i['item_id']:i for i in items}.values()),records=records,
                automatic_confirmation=False)
    packet['fingerprint']=fingerprint(packet);packet['elapsed_seconds']=round(time.monotonic()-start,3)
    verify(packet,folder,data)
    frozen.write_text(json.dumps(packet,ensure_ascii=False,indent=2),'utf-8')
    return frozen,packet


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for flag in ('proposal-dir','identities','review','index'):parser.add_argument('--'+flag,type=Path,required=True)
    args=parser.parse_args();path,packet=build(args.proposal_dir.resolve(),args.identities.resolve(),args.review.resolve(),args.index.resolve())
    print(json.dumps(dict(output=str(path),records=len(packet['records']),items=len(packet['items']),seconds=packet['elapsed_seconds'],fingerprint=packet['fingerprint']),ensure_ascii=False))

if __name__=='__main__':main()
