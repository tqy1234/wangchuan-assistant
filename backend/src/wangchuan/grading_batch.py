"""Freeze predictions for all screenshot regions before any human grading."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

import cv2
from PIL import Image

from .grading_regions import regions_for, PROFILE_VERSION
from .wiki_vector_index import load_index, read_wiki_assets
from .wiki_vector_match import WikiMatcher, MATCH_CONFIG

PREPROCESSING = {"minimum_short_edge": 96, "maximum_upscale": 4, "resampling": "LANCZOS", "adds_information": False}
OLD_FILES = {"0ab4314316ce7198b6d999fe281036f9.jpg","47d2391e1b40dec975d48ebe0623568e_0.png",
             "54857984a2c7a03d4d069c3a2161f23e_0.png","636b572f43b45a3bbf0009a6e228f295.jpg",
             "cc08d6dd31a5103a250940b1ec5808c2.png","f5d6993deef91d2ea47e2f695bac39c9_0.png"}


def canonical_hash(value) -> str:
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",", ":")).encode()).hexdigest()


def make_batch(project: Path, index_metadata_path: Path) -> tuple[dict, Path]:
    data=project/'runtime-data'
    metadata=json.loads(index_metadata_path.read_text(encoding='utf-8'))
    assets,_=read_wiki_assets(data)
    expected={(a['asset_id'],a['sha256'],a['character_id']) for a in assets}
    assert expected=={(a['asset_id'],a['sha256'],a['character_id']) for a in metadata['assets']}
    cv2.setNumThreads(1)
    matcher=WikiMatcher(load_index(data,metadata))
    paths=sorted(p for p in (project/'samples').rglob('*') if p.is_file() and p.suffix.lower() in ('.png','.jpg','.jpeg','.webp'))
    source_plans=[]
    for path in paths:
        raw=path.read_bytes()
        with Image.open(path) as image:width,height=image.size
        plan=regions_for(path.name,width,height)
        cohort='previous_unlabeled' if path.name in OLD_FILES else 'new_unlabeled'
        if path.name.startswith('636b'):cohort='regression_known'
        if path.name.startswith('9ef'):cohort='duplicate_variant'
        source_plans.append({'image_id':hashlib.sha256(raw).hexdigest()[:16],
            'filename':path.name,'relative_path':path.relative_to(project).as_posix(),
            'sha256':hashlib.sha256(raw).hexdigest(),'width':width,'height':height,
            'cohort':cohort,'near_duplicate_group':'history_redbox_pair' if path.name.startswith(('9ef','f4ef')) else None,
            **plan})
    seed=canonical_hash({'sources':source_plans,'index_id':metadata['index_id'],'matching':MATCH_CONFIG,'preprocessing':PREPROCESSING})[:16]
    folder=data/'grading-batches'/seed;folder.mkdir(parents=True,exist_ok=True)
    crop_folder=folder/'crops';crop_folder.mkdir(exist_ok=True)
    items=[];cache={};started=time.perf_counter()
    for source in source_plans:
        with Image.open(project/source['relative_path']) as opened:image=opened.convert('RGB')
        for region in source['regions']:
            crop=image.crop(tuple(region['bbox_px']))
            raw_key=hashlib.sha256(str(crop.size).encode()+crop.tobytes()).hexdigest()
            factor=min(PREPROCESSING['maximum_upscale'],max(1.,PREPROCESSING['minimum_short_edge']/min(crop.size)))
            size=(round(crop.width*factor),round(crop.height*factor))
            query=crop.resize(size,Image.Resampling.LANCZOS) if factor>1 else crop
            reused=raw_key in cache
            start=time.perf_counter()
            prediction=copy.deepcopy(cache[raw_key]) if reused else matcher.match(query)
            if not reused:cache[raw_key]=copy.deepcopy(prediction)
            item_id=source['image_id']+':'+region['region_id']
            name=hashlib.sha256(item_id.encode()).hexdigest()[:20]+'.png'
            path=crop_folder/name
            if not path.exists():crop.save(path,format='PNG')
            items.append({'item_id':item_id,'image_id':source['image_id'],'page_type':source['page_type'],
                'cohort':source['cohort'],**region,**prediction,
                'crop_path':path.relative_to(data).as_posix(),'crop_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                'pixel_fingerprint':raw_key,'original_crop_size':list(crop.size),
                'matching_input_size':list(query.size),'query_upscale':round(factor,6),
                'prediction_cache_reused':reused,'elapsed_seconds':round(time.perf_counter()-start,6)})
        print(f"已匹配 {source['filename']}：{len(source['regions'])}区域，跳过{len(source['skipped_regions'])}个极小截断片段",flush=True)
    # Packet identity excludes timestamps/timing but pins every source, ROI and original candidate.
    identity={'seed':seed,'items':[{k:v for k,v in item.items() if k not in ('elapsed_seconds','prediction_cache_reused')} for item in items]}
    fingerprint=canonical_hash(identity)
    connection=sqlite3.connect((data/'assistant.db').as_uri()+'?mode=ro',uri=True)
    catalog=[{'id':row[0],'name':row[1]} for row in connection.execute('SELECT id,name FROM characters ORDER BY name')]
    connection.close()
    packet={'schema_version':1,'batch_id':'screenshots-'+seed,'prediction_fingerprint':fingerprint,
        'generated_at':datetime.now(timezone.utc).isoformat(),'reference_index_id':metadata['index_id'],
        'reference_asset_count':len(metadata['assets']),'reference_character_count':metadata['character_count'],
        'matching_config':MATCH_CONFIG,'preprocessing':PREPROCESSING,'profile_version':PROFILE_VERSION,
        'reference_uses_game_labels':False,'sources':source_plans,'items':items,'catalog':catalog,
        'summary':{'images':len(source_plans),'regions':len(items),'page_types':dict(Counter(s['page_type'] for s in source_plans)),
            'region_types':dict(Counter(i['region_kind'] for i in items)),
            'geometry_supported':sum(i['decision']=='geometry_supported_candidate' for i in items),
            'skipped_fragments':sum(len(s['skipped_regions']) for s in source_plans),
            'unique_crop_pixels':len(cache),'elapsed_seconds':round(time.perf_counter()-started,3)}}
    output=folder/'predictions.json'
    if output.exists():
        previous=json.loads(output.read_text(encoding='utf-8'))
        if previous['prediction_fingerprint']!=fingerprint:
            raise ValueError('同一批几何配置的预测发生变化，请另建版本，未覆盖旧批次')
        return previous,folder
    output.write_text(json.dumps(packet,ensure_ascii=False,indent=2),encoding='utf-8')
    return packet,folder
