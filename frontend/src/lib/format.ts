/** 43890.05 -> "43,890.1"   1.03e19 -> "1.03e+19" */
export function cost(x: number | null | undefined): string {
  if (x === null || x === undefined) return "-";
  if (x >= 1e9) return x.toExponential(2);
  return x.toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
}

export function rows(x: number | null | undefined): string {
  if (x === null || x === undefined) return "-";
  if (x >= 1e9) return x.toExponential(2);
  return Math.round(x).toLocaleString("en-US");
}

export function ratio(x: number | null | undefined): string {
  if (x === null || x === undefined) return "-";
  if (x >= 1e9) return `${x.toExponential(1)}x`;
  if (x >= 100) return `${Math.round(x).toLocaleString("en-US")}x`;
  return `${x.toFixed(1)}x`;
}

export function seconds(x: number | null | undefined): string {
  if (x === null || x === undefined) return "-";
  return x < 1 ? `${(x * 1000).toFixed(0)} ms` : `${x.toFixed(2)} s`;
}