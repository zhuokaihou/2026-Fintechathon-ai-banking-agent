const DAY = 86_400_000;
type BalancePoint = {label: string; value_fen: number};

export function cashflowTrend(points: BalancePoint[], opening: number | null, asOf: string, endExclusive?: string) {
  if (!points.length) return [];
  // Old NOVA snapshots contain dates and the query instant, but no explicit end.
  // Each projection covers a whole number of 24-hour periods, even from mid-day.
  const dayEnds = points.map(point => Date.parse(point.label + 'T00:00:00+08:00') + DAY);
  const start = Date.parse(asOf);
  const end = endExclusive ? Date.parse(endExclusive)
    : start + Math.floor((dayEnds[dayEnds.length - 1] - start) / DAY) * DAY;
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start ||
      dayEnds.some((at, i) => !Number.isFinite(at) || (i > 0 && at <= dayEnds[i - 1]))) return [];

  const initial = opening ?? points[0].value_fen;
  const radius = Math.min(10 * DAY, (end - start) / 3);
  const changes = points.flatMap((point, i) => {
    const delta = point.value_fen - (i === 0 ? initial : points[i - 1].value_fen);
    if (!delta) return [];
    const at = Math.min(end, dayEnds[i]);
    return [{delta, from: Math.max(start, at - radius), to: Math.min(end, at + radius)}];
  });

  // Spread each net change once. Smoothstep has zero slope at both boundaries.
  // Opposite timing for inflows and outflows keeps the three balances ordered.
  const steps = Math.max(24, Math.ceil((end - start) / DAY) * 4);
  return Array.from({length: steps + 1}, (_, index) => {
    const at = start + (end - start) * index / steps;
    let center = initial;
    let spread = 0;
    for (const {delta, from, to} of changes) {
      const u = Math.max(0, Math.min(1, (at - from) / (to - from)));
      const share = u * u * (3 - 2 * u);
      center += delta * share;
      spread += Math.abs(delta) * share * (1 - share);
    }
    return {at, low: Math.round(center - spread), reference: Math.round(center), high: Math.round(center + spread)};
  });
}

type Series = {name: string; points: BalancePoint[]};

export function chartTrends(series: Series[], opening: number | null, asOf: string, end?: string) {
  const find = (name: string) => series.find(line => line.name === name)?.points;
  const baseline = find('基准估计');
  const path = find('假设情景') ?? baseline ?? series[0]?.points ?? [];
  const points = cashflowTrend(path, opening, asOf, end);
  const matchesDates = (other?: BalancePoint[]): other is BalancePoint[] =>
    !!other && other.length === path.length && other.every((p, i) => p.label === path[i].label);
  const tight = find('历史高支出'), loose = find('历史低支出');
  // Historical spend bounds refer to the baseline. A custom scenario has its own timing comparison.
  if (matchesDates(baseline) && baseline.every((p, i) => p.value_fen === path[i].value_fen)
      && matchesDates(tight) && matchesDates(loose) && loose.some((p, i) => p.value_fen > tight[i].value_fen)) {
    const upper = cashflowTrend(loose, opening, asOf, end);
    const lower = cashflowTrend(tight, opening, asOf, end);
    return {historical:true, path, points:points.map((p,i)=>({...p, low:lower[i].reference, high:upper[i].reference}))};
  }
  return {historical:false, path, points};
}
