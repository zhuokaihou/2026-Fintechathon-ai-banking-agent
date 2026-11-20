import sharpeSnapshot from './sharpeSnapshot.json';

const snapshotValues: Readonly<Partial<Record<string, number>>> = sharpeSnapshot.one_year_by_fund_code;
export type SavedSharpe = { value: number };

export function oneYearSharpe(productId: string, saved?: SavedSharpe | null): number | undefined {
  if (typeof saved?.value === 'number' && Number.isFinite(saved.value)) return saved.value;
  const value = snapshotValues[productId];
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}
