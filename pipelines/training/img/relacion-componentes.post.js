// Retoque post-render: la flecha data_processing -> Feature Storage como una "L" (sube y dobla a la derecha).
(() => {
  const svg = document.querySelector('pre.mermaid svg');
  const box = (id) => {
    const g = svg.querySelector(`[id*="flowchart-${id}-"]`);
    const b = g.getBBox(), t = g.transform.baseVal.consolidate().matrix;
    return { x: b.x + t.e, y: b.y + t.f, w: b.width, h: b.height };
  };
  const dp = box('DP'), fs = box('FS');
  const x0 = dp.x + dp.w - 18, y0 = dp.y;          // esquina superior derecha de data_processing
  const yF = fs.y + fs.h / 2, xF = fs.x;           // costado izquierdo de Feature Storage
  const path = svg.querySelector('path[id$="L_DP_FS_0"]');
  path.setAttribute('d', `M${x0},${y0} L${x0},${yF} L${xF - 1},${yF}`);
  const lbl = svg.querySelector('g.label[data-id="L_DP_FS_0"]').closest('g.edgeLabel');
  lbl.setAttribute('transform', `translate(${(x0 + xF) / 2}, ${yF})`);
})();
