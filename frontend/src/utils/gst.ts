/** CGST and SGST of a GST amount, in whole paise: an odd paisa goes to CGST (571.43 -> 285.72 + 285.71).
 * The server uses the same rule (bill_gst.split_paise), so a preview always shows exactly what Tally gets. */
export function splitGst(gst: number): [number, number] {
  const p = Math.round((Number(gst) || 0) * 100);
  const c = Math.ceil(p / 2);
  return [c / 100, (p - c) / 100];
}

/** The GST inside an amount that includes it, at a rate: 1,20,000 at 18% -> 18,305.08. */
export function gstInside(amount: number, rate: number): number {
  return rate > 0 ? Math.round(((amount * rate) / (100 + rate)) * 100) / 100 : 0;
}

/** The GST rate behind an amount: the usual rate it fits (within a rupee), else the exact one. Same rule as the server. */
export function usualRate(base: number, gst: number): number {
  if (!(base > 0 && gst > 0)) return 0;
  const [diff, rate] = [0.25, 3, 5, 12, 18, 28, 40].map((r) => [Math.abs((base * r) / 100 - gst), r]).sort((a, b) => a[0] - b[0])[0];
  return diff <= 1 && diff <= gst * 0.05 + 0.01 ? rate : Math.round((gst * 1000000) / base) / 10000;
}
