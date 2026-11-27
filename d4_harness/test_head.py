"""Image regressions using a textured synthetic towel, orange loop and moving jaws."""
import os
import unittest
from pathlib import Path
import cv2
import numpy as np
from head import HeadObserver

LOOP = np.zeros((9, 22, 4), dtype=np.uint8)
cv2.fillPoly(LOOP, [np.array([(1, 0), (17, 2), (21, 4), (21, 7), (18, 8), (1, 4)], np.int32)],
             (10, 172, 231, 255))
NOISE = np.random.default_rng(47).normal(0,4,(360,640))


def scene(free_y, jaws=True, tag=True, shift=0, cover=False, left_offset=0):
    """The free edge passes the crease while the bottom layer remains on the table."""
    table = np.full((360,640,3),160,np.uint8)
    x0,x1,initial,near = 213+shift,389+shift,112,232
    crease = (initial+near)//2
    top = min(free_y, crease)
    base = (194+NOISE[top:near+1,x0:x1+1]).clip(0,255).astype(np.uint8)
    table[top:near+1,x0:x1+1]=base[:,:,None]
    if free_y>crease:
        layer = (205+NOISE[crease:free_y+1,x0:x1+1]).clip(0,255).astype(np.uint8)
        table[crease:free_y+1,x0:x1+1]=layer[:,:,None]
    if tag:
        h,w=LOOP.shape[:2]
        roi=table[free_y-h//2:free_y-h//2+h,x1+1:x1+1+w]
        np.copyto(roi,LOOP[:,:,:3],where=(LOOP[:,:,3:4]>0))
    if jaws:
        for end,sign,dy in [(x0,-1,left_offset),(x1,1,0)]:
            y=free_y+dy
            pts=np.array([[end,y],[end+sign*9,y-12],[end+sign*21,y-20],
                          [end+sign*39,y-22],[end+sign*39,y-12],[end+sign*15,y-7]],np.int32)
            cv2.fillPoly(table,[pts],(40,40,40))
    if cover:
        cv2.rectangle(table,(x0-10,near-22),(x1+30,near+18),(124,124,124),-1)
    return table


def head_sequence(cover=False, tag=True, left_offset=0):
    """Yield (stage name, BGR frame) for the test. Stage names never reach HeadObserver."""
    for _ in range(3):
        yield 'flat',scene(112,jaws=False)
    poses={'contact':[112,112,112,115,120], 'lift':[128,136,145,155],
           'turn':[165,173,184,195,205,214], 'align':[222,229,231,232,232,232,232]}
    n=0
    for stage,levels in poses.items():
        for y in levels:
            yield stage,scene(y,shift=min(6,n//3),tag=tag or y<214,
                              cover=cover and y>=214,left_offset=left_offset if y>=214 else 0)
            n+=1
    for stage in ['release','release','settled','settled']:
        yield stage,scene(232,jaws=False,shift=6,tag=tag,cover=cover)


class HeadImageTests(unittest.TestCase):
    def evaluate(self, frames):
        observer=HeadObserver()
        return [(stage,observer.update(image)) for stage,image in frames]

    def test_both_corners_reach_preserved_target(self):
        rows=self.evaluate(head_sequence())
        first=lambda pred: next(i for i,(stage,result) in enumerate(rows) if pred(stage,result))
        flat=first(lambda s,r: r['flat'] is True)
        grasp=first(lambda s,r: r['lifted'] and r['grip_geometry']=='corner' and r['same_edge'] is True)
        reach=first(lambda s,r: r['near_target'] is True)
        release=first(lambda s,r: s=='settled' and r['compact'] and r['grippers_clear'])
        self.assertLess(flat,grasp)
        self.assertLess(grasp,reach)
        self.assertLess(reach,release)
        self.assertTrue(rows[reach][1]['metrics']['target_edge_tracked'])

    def test_incomplete_observations_cannot_confirm_target(self):
        for frames in (head_sequence(cover=True),head_sequence(tag=False),head_sequence(left_offset=-40),
                       [('terminal',scene(232,jaws=False))]*8):
            with self.subTest():
                rows=self.evaluate(frames)
                self.assertFalse(any(r['near_target'] is True for _,r in rows))

    def test_full_occlusion_breaks_corner_custody(self):
        frames=list(head_sequence())
        i=next(i for i,(s,_) in enumerate(frames) if s=='turn')
        blank=np.full_like(frames[i][1],160)
        rows=self.evaluate(frames[:i]+[('hidden',blank)]*4+frames[i:])
        self.assertTrue(any(r['same_edge'] is True for _,r in rows[:i]))
        self.assertFalse(any(r['near_target'] is True for _,r in rows[i:]))

    def test_425_recorded_side_grasp_and_terminal_only(self):
        evidence=Path(os.environ.get("D4_RECORDINGS", Path(__file__).resolve().parent.parent/'field_pack'/'425_d4'))
        full=evidence/'local-observation-20261127200933-ukaQ6V'
        terminal=evidence/'local-observation-20261127200448'
        if not full.is_dir() or not terminal.is_dir():
            self.skipTest('425 source recordings are not installed')
        def read_frames(files):
            for f in files:
                yield 'recorded',cv2.imdecode(np.fromfile(f,np.uint8),cv2.IMREAD_COLOR)
        # Labelled clip only: file sequence numbers 1790–2110 span the approach and retreat.
        files=[f for f in sorted(full.glob('head-*.jpg')) if 1790<=int(f.stem.split('-')[-1])<=2110]
        self.assertGreater(len(files),300)
        rows=self.evaluate(read_frames(files[::2]))
        self.assertTrue(any(r['grip_geometry']=='edge' and r['same_edge'] is False for _,r in rows))
        for key in ['lifted','traversed','compact']:
            self.assertTrue(any(r[key] is True for _,r in rows),key)
        self.assertFalse(any(r['same_edge'] is True or r['near_target'] is True for _,r in rows))
        rows=self.evaluate(read_frames(sorted(terminal.glob('head-*.jpg'))))
        self.assertEqual(len(rows),8)
        self.assertFalse(any(r['lifted'] or r['traversed'] or r['near_target'] or r['compact'] for _,r in rows))


if __name__ == '__main__':
    unittest.main()
