// The workspace and NOVA use the same visual encoding for the same projection series.
export const cashflowLineStyles: Record<string, {
  color: string;
  width: number;
  type: 'solid' | 'dashed' | 'dotted' | number[];
}> = {
  '基准估计': { color: '#984306', width: 3, type: 'solid' },
  '假设情景': { color: '#087580', width: 2.5, type: 'dashed' },
  '仅已知计划': { color: '#63558b', width: 1.5, type: [8, 4, 2, 4] },
  '历史高支出': { color: '#935270', width: 1.5, type: 'dotted' },
  '历史低支出': { color: '#526b91', width: 1.5, type: [4, 5] },
};
