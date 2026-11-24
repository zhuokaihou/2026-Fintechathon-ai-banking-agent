export type SavedSharpe = { value: number };

/** 近一年夏普比率只来自后端（市场缓存或后端随版本发布的快照），前端不再自带数据。 */
export function oneYearSharpe(saved?: SavedSharpe | null): number | undefined {
  return candidateSharpe(saved?.value);
}

export function candidateSharpe(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}
