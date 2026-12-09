/**
 * hashHeap.js —— 支持「减少键（decrease-key）」的二叉最小堆（开放集）
 *
 * 移植/改进自 UMPK `Umpk.Pathfinding.Core.BinaryHeapOpenSet`：
 *   - 排序键为 F = G + H 最小优先；F 相等时按 H 小优先；再相等按插入序号（保证确定性，
 *     同输入必出同路径）。
 *   - 关键改进：节点记录自己的堆内下标 heapIndex，当某个已入堆节点的 G 被改小（找到更优
 *     父路径）时，调用 update(node) 只需「上浮」，而【不是】像旧版 astar.js 那样把同一个
 *     节点对象重复 push 进堆——旧做法会让同一格子被反复展开、堆体积指数增长，在 20k 节点
 *     预算下极易把预算浪费在重复节点上，长距离/复杂地形直接搜不完。
 *
 * 注意：节点需带字段 { f, h, g, heapIndex, seq }，由 astar.js 维护。
 */

let SEQ = 1;

class PathHeap {
  constructor(initialCapacity = 1024) {
    this._a = [];
  }

  get size() { return this._a.length; }

  isEmpty() { return this._a.length === 0; }

  /** 比较：F 小者优先；F 相等 H 小者优先；再相等 seq 小者优先（确定性）。 */
  _less(a, b) {
    if (a.f !== b.f) return a.f < b.f;
    if (a.h !== b.h) return a.h < b.h;
    return (a.seq || 0) < (b.seq || 0);
  }

  push(node) {
    node.heapIndex = this._a.length;
    if (!node.seq) node.seq = SEQ++;
    this._a.push(node);
    this._siftUp(this._a.length - 1);
  }

  pop() {
    const a = this._a;
    if (a.length === 0) return null;
    const top = a[0];
    const last = a.pop();
    if (a.length > 0) {
      a[0] = last;
      a[0].heapIndex = 0;
      this._siftDown(0);
    }
    top.heapIndex = -1;
    return top;
  }

  /** 减少键后恢复堆序（只会上浮）。 */
  update(node) {
    if (node.heapIndex >= 0 && node.heapIndex < this._a.length) {
      this._siftUp(node.heapIndex);
    }
  }

  _siftUp(i) {
    const a = this._a;
    const node = a[i];
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (!this._less(node, a[parent])) break;
      a[i] = a[parent];
      a[i].heapIndex = i;
      i = parent;
    }
    a[i] = node;
    node.heapIndex = i;
  }

  _siftDown(i) {
    const a = this._a;
    const node = a[i];
    const half = a.length >> 1;
    while (i < half) {
      const left = (i << 1) + 1;
      const right = left + 1;
      let best = left;
      if (right < a.length && this._less(a[right], a[left])) best = right;
      if (!this._less(a[best], node)) break;
      a[i] = a[best];
      a[i].heapIndex = i;
      i = best;
    }
    a[i] = node;
    node.heapIndex = i;
  }
}

module.exports = { PathHeap };
