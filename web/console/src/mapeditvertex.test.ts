// 1.1-11 地图编辑器拖顶点:纯函数
import { describe, expect, it } from "vitest";
import type { Pt } from "./mapview";
import { checkShape, insertPoint, midpoints, movePoint, openRing, polyArea, removePoint, selfIntersects, shapePoints,
  snap, start, translate, withPoints, otherVertices } from "./mapeditops";

const SQ: Pt[] = [[0, 0], [2, 0], [2, 2], [0, 2]];
const B = { x0: -10, y0: -10, x1: 10, y1: 10 };

describe("1.1-11 顶点", () => {
  it("挪、加、删、整块平移", () => {
    expect(movePoint(SQ, 2, [3, 3])[2]).toEqual([3, 3]);
    expect(insertPoint(SQ, 0, [1, -1])).toEqual([[0, 0], [1, -1], [2, 0], [2, 2], [0, 2]]);
    expect(insertPoint(SQ, 3, [-1, 1])).toEqual([[0, 0], [2, 0], [2, 2], [0, 2], [-1, 1]]);
    expect(removePoint(SQ, 1, 3)).toEqual([[0, 0], [2, 2], [0, 2]]);
    expect(removePoint(SQ.slice(0, 3), 0, 3)).toBeNull();
    expect(translate(SQ, 1, -1)[0]).toEqual([1, -1]);
  });

  it("中点:多边形含回到起点那条边,线不含", () => {
    expect(midpoints(SQ, true)).toHaveLength(4);
    expect(midpoints(SQ, true)[3]).toEqual([0, 1]);
    expect(midpoints([[0, 0], [2, 0], [2, 2]], false)).toEqual([[1, 0], [2, 1]]);
  });

  it("首尾重复的那个点拖之前去掉", () => {
    expect(openRing([...SQ, [0, 0]])).toEqual(SQ);
    expect(openRing(SQ)).toEqual(SQ);
  });

  it("检查:交叉、太小、出图都拒;正常的过", () => {
    expect(checkShape(SQ, false, B)).toBeNull();
    const bow: Pt[] = [[0, 0], [2, 2], [2, 0], [0, 2]];
    expect(selfIntersects(bow, true)).toBe(true);
    expect(checkShape(bow, false, B)).toBe("crossed");
    expect(checkShape([[0, 0], [0.1, 0], [0.1, 0.1]], false, B)).toBe("tiny");
    expect(checkShape(movePoint(SQ, 0, [-11, 0]), false, B)).toBe("outside");
    expect(polyArea(SQ)).toBe(4);
    // 虚拟墙:不查面积;折回来交叉也拒
    expect(checkShape([[0, 0], [1, 0]], true, B)).toBeNull();
    expect(checkShape([[0, 0], [2, 2], [2, 0], [0, 2]], true, B)).toBe("crossed");
  });

  it("吸附:0.2 m 以内吸到别的形状的顶点,远了不吸", () => {
    expect(snap([2.15, 0], [[2.3, 0]])).toEqual([2.3, 0]);
    expect(snap([2.0, 0], [[2.3, 0]])).toEqual([2.0, 0]);
  });

  it("禁行区、虚拟墙、区域、特殊地面:拿点、换点;别的顶点不含自己", () => {
    let s = start({ rotate_deg: null, basemap: null, regions: [{ name: "Lobby", polygon: SQ }],
      terrain: [{ id: "t1", kind: "grass", polygon: SQ, slow_mps: null }] },
    [{ id: "z1", kind: "nogo", label: "Pond", polygon: SQ }, { id: "w1", kind: "nogo", label: "Wall", polygon: [], wall: [[5, 5], [6, 5]] }]).now;
    expect(shapePoints(s, { kind: "zone", index: 1 })).toEqual([[5, 5], [6, 5]]);
    s = withPoints(s, { kind: "zone", index: 1 }, [[5, 5], [7, 5]]);
    expect(s.zones[1].wall).toEqual([[5, 5], [7, 5]]);
    expect(s.zones[1].polygon).toEqual([]);
    s = withPoints(s, { kind: "region", index: 0 }, translate(SQ, 1, 0));
    expect(s.display.regions[0].polygon[0]).toEqual([1, 0]);
    expect(s.display.terrain[0].polygon[0]).toEqual([0, 0]);   // 别的不动
    expect(otherVertices(s, { kind: "zone", index: 0 })).toContainEqual([7, 5]);
    expect(otherVertices(s, { kind: "zone", index: 1 })).not.toContainEqual([7, 5]);
  });
});
