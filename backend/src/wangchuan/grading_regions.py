"""Batch-reviewed page geometries. These profiles locate regions, not identities."""
from __future__ import annotations

from .bp_frame_layout import completed_bp_boxes

PAGE_TYPES = {
    "0ab4314316ce7198b6d999fe281036f9.jpg": "history_list",
    "1fee0032b29132af884ba5f72f1746cc.jpg": "victory_awards",
    "456c3a044b1fc2e678d2d7d38cf69e89.jpg": "battle",
    "47d2391e1b40dec975d48ebe0623568e_0.png": "versus",
    "4cf01a339aab30f110e3356870d5e077.jpg": "history_list",
    "54857984a2c7a03d4d069c3a2161f23e_0.png": "versus",
    "636b572f43b45a3bbf0009a6e228f295.jpg": "bp_complete",
    "9ef3314e5c3f6ffa7f8d0107eeac7155.png": "history_list",
    "a1ca30fa1387dbc1a01e776c9f651782.jpg": "battle",
    "cc08d6dd31a5103a250940b1ec5808c2.png": "bp_complete",
    "f4ef00dda62ede3b5077afff3d4f6e26.png": "history_list",
    "f5d6993deef91d2ea47e2f695bac39c9_0.png": "history_list",
}
PROFILE_VERSION = "sample_pages_v1"


def regions_for(filename: str, width: int, height: int) -> dict:
    page = PAGE_TYPES.get(filename, "unclassified")
    regions, skipped = [], []

    def add(identifier, box, kind, label, flags=None, visible=None):
        intended = [int(round(v)) for v in box]
        x0,y0,x1,y1 = intended
        x0,y0,x1,y1 = max(0,x0),max(0,y0),min(width,x1),min(height,y1)
        if visible:
            x0,y0,x1,y1 = max(x0,visible[0]),max(y0,visible[1]),min(x1,visible[2]),min(y1,visible[3])
        quality = list(flags or [])
        if x1 <= x0 or y1 <= y0 or (y1-y0) < .45 * max(1,intended[3]-intended[1]):
            skipped.append({"region_id":identifier,"intended_bbox":intended,"reason":"可见片段太少，无法形成可判人物区域"})
            return
        if [x0,y0,x1,y1] != intended: quality.append("partial_crop")
        if min(x1-x0,y1-y0) < 32: quality.append("very_low_resolution")
        elif min(x1-x0,y1-y0) < 64: quality.append("low_resolution")
        regions.append({"region_id":identifier,"bbox_px":[x0,y0,x1,y1],"region_kind":kind,
                        "region_label":label,"quality_flags":sorted(set(quality))})

    if page == "bp_complete":
        for slot in completed_bp_boxes(width,height):
            add(slot['slot_id'],slot['bbox_px'],'bp_art',f"{'左' if slot['screen_side']=='left' else '右'}侧第{slot['slot_index']}槽")
    elif page == "versus":
        left=[(66,116),(121,77),(176,46),(230,25),(286,15)]
        right=[(310,210),(365,200),(421,178),(475,149),(528,117)]
        for side,locations in (("left",left),("right",right)):
            for index,(x,y) in enumerate(locations,1):
                # Exclude vertical name text, stars, levels and card border.
                box=[(x+8)*width/648,(y+10)*height/299,(x+45)*width/648,(y+63)*height/299]
                add(f"card_{side}_{index}",box,'versus_art',f"{'左上' if side=='left' else '右下'}队卡面{index}",["small_original"])
    elif page == "history_list":
        if filename.startswith('0ab'):
            xs,ys,size,visible=[927,1009,1091,1173,1255],[104+104*i for i in range(7)],74,[0,112,width,771]
        elif filename.startswith('f5d'):
            xs,ys,size,visible=[312,340,368,395,423],[15,50,85,120,155,190,226],26,[0,47,width,256]
        elif filename.startswith('4cf'):
            xs,ys,size,visible=[946,1048,1151,1253,1355],[164+130*i for i in range(7)],92,[0,150,width,970]
        else:
            xs,ys,size,visible=[1000,1116,1232,1348,1464],[136+148*i for i in range(7)],104,[0,115,width,height]
        for row,y in enumerate(ys,1):
            for col,x in enumerate(xs,1):
                box=[x+.08*size,y+.15*size,x+.92*size,y+.78*size]
                flags=["partial_source_row"] if y<visible[1] or y+size>visible[3] else []
                add(f"row_{row}_avatar_{col}",box,'history_avatar',f"战绩第{row}行／头像{col}",flags,visible)
    elif page == "battle":
        centers=([762,854,945,1038,1129,1221,1314,1406,1497] if filename.startswith('456')
                 else [669,762,854,945,1038,1129,1221,1314,1406,1497])
        for index,x in enumerate(centers,1):
            add(f"action_avatar_{index}",[x-36,985,x+36,1057],'battle_action_avatar',f"行动条头像{index}",["battle_ui"])
        add('active_portrait',[1775,870,1945,1030],'battle_active_portrait','右下当前行动形象',["may_repeat_action_avatar"])
    elif page == "victory_awards":
        for index,x in enumerate([774,988,1204],1):
            add(f"award_avatar_{index}",[x-41,808,x+41,886],'award_avatar',f"称号展示头像{index}")
    return {"page_type":page,"profile_version":PROFILE_VERSION,"regions":regions,"skipped_regions":skipped,
            "classification_source":"batch_visual_review","automatic_page_classifier":False}
