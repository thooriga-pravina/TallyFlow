import React from 'react';
import { Plus, Trash2, X } from 'lucide-react';
import { TypeOrPick } from '../Common/TypeOrPick';
import { GstBoxes, gstDiffers } from '../Gst/GstBoxes';

/** One line of a bill with several items / GST rates. The amount is before GST, or holds the GST when "GST is included".
 *  `customRate`: the user is typing their own GST %. */
export interface BillLineDraft { item: string; group: string; amount: string; rate: string; customRate?: boolean; gstTyped?: number | null }
export type GstKind = 'intra' | 'inter';

export const GST_RATES = ['0', '5', '12', '18', '28'];
export const emptyLine = (group = 'Fixed Assets'): BillLineDraft => ({ item: '', group, amount: '', rate: '18' });
const money2 = (n: number) => Math.round(n * 100) / 100;
/** One line split into the amount before GST and its GST. Included: the two add up to exactly what was typed. */
export function lineParts(l: BillLineDraft, included = false) {
  const typed = parseFloat(l.amount) || 0;
  const rate = parseFloat(l.rate) || 0;
  const own = rate > 0 ? l.gstTyped ?? null : null;            // CGST + SGST / IGST typed as on the bill
  if (!included) return { base: typed, gst: own ?? money2((typed * rate) / 100) };
  const base = money2((typed * 100) / (100 + rate));
  return own === null ? { base, gst: money2(typed - base) } : { base: money2(typed - own), gst: own };
}

/** Before GST, GST and total of the lines. */
export function lineTotals(lines: BillLineDraft[], included = false) {
  const base = money2(lines.reduce((s, l) => s + lineParts(l, included).base, 0));
  const gst = money2(lines.reduce((s, l) => s + lineParts(l, included).gst, 0));
  return { base, gst, total: money2(base + gst) };
}

/** What is wrong with the lines, '' when they can be posted. */
export function linesProblem(lines: BillLineDraft[], included = false): string {
  if (lines.length < 2) return 'Add at least two lines, or switch back to one item.';
  for (const [i, l] of lines.entries()) {
    if (l.item.trim().length < 2) return `Line ${i + 1}: type the item (at least 2 letters).`;
    if (!l.group.trim()) return `Line ${i + 1}: choose the Tally group.`;
    if (!((parseFloat(l.amount) || 0) > 0)) return `Line ${i + 1}: type the amount${included ? '' : ' before GST'}.`;
    const rate = parseFloat(l.rate);
    if (l.customRate && !(rate >= 0 && rate <= 100)) return `Line ${i + 1}: type the GST % (0 to 100).`;
    if (l.gstTyped != null && rate > 0) {
      const wrong = gstDiffers(l.gstTyped, lineParts({ ...l, gstTyped: null }, included).gst, `Line ${i + 1}: GST`);
      if (wrong) return wrong;
    }
  }
  return '';
}

/** The server takes the amount before GST; when the GST was included, its exact GST goes with it so the total matches the bill. */
export const toPayload = (lines: BillLineDraft[], included = false) =>
  lines.map((l) => ({ item: l.item.trim(), group: l.group.trim() || 'Fixed Assets', amount: lineParts(l, included).base,
    gst_rate: parseFloat(l.rate) || 0, ...(included || (l.gstTyped != null && parseFloat(l.rate) > 0) ? { gst_amount: lineParts(l, included).gst } : {}) }));

interface Props {
  lines: BillLineDraft[]; onChange: (l: BillLineDraft[]) => void; items: string[]; groups: string[];
  included: boolean; onIncluded: (v: boolean) => void; gstKind: GstKind; onGstKind: (k: GstKind) => void;
}

const CUSTOM_RATE = '__custom__';
const seg = (on: boolean) => `px-3 py-1.5 ${on ? 'bg-primary text-white' : 'text-text-muted hover:text-text hover:bg-surface-raised'}`;
const segBox = 'flex rounded-lg border border-border overflow-hidden text-2xs font-bold';
const th = 'font-bold pb-1 pr-2 whitespace-nowrap';
const star = <span className="text-error"> *</span>;

const cell = 'w-full bg-background border border-border text-text text-xs rounded py-2 px-2 focus:outline-none focus:border-primary';
const inr = (n: number) => `₹${n.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

/** The lines of a bill: item, Tally group, amount and GST rate, with GST included / extra and the state above, totals under. */
export const BillLines: React.FC<Props> = ({ lines, onChange, items, groups, included, onIncluded, gstKind, onGstKind }) => {
  // a new amount or rate: its GST is worked out again
  const change = (i: number, patch: Partial<BillLineDraft>) => onChange(lines.map((l, j) => (j === i ? { ...l, ...('amount' in patch || 'rate' in patch ? { gstTyped: null } : {}), ...patch } : l)));
  const forgetTyped = () => onChange(lines.map((l) => ({ ...l, gstTyped: null })));
  const set = (i: number, k: 'item' | 'group' | 'amount' | 'rate', v: string) => change(i, { [k]: v });
  const t = lineTotals(lines, included);
  return (
    <div className="space-y-2" data-testid="bill-lines">
      <datalist id="bill-line-items">{items.map((x) => <option key={x} value={x} />)}</datalist>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="flex items-center gap-2">
          <span className="text-2xs uppercase tracking-wider text-text-muted font-bold">GST is</span>
          <div className={segBox} role="radiogroup" aria-label="GST is">
            {([[false, 'Extra', 'GST is extra'], [true, 'Included', 'GST is included']] as [boolean, string, string][]).map(([v, text, full]) => (
              <button key={text} type="button" role="radio" aria-label={full} aria-checked={included === v} onClick={() => { forgetTyped(); onIncluded(v); }} className={seg(included === v)}>{text}</button>))}
          </div>
        </div>
        <div className={segBox} role="radiogroup" aria-label="GST type">
          {([['intra', 'Same state: CGST + SGST'], ['inter', 'Other state: IGST']] as [GstKind, string][]).map(([k, text]) => (
            <button key={k} type="button" role="radio" aria-checked={gstKind === k} onClick={() => { forgetTyped(); onGstKind(k); }} className={seg(gstKind === k)}>{text}</button>))}
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-2xs uppercase tracking-wider text-text-muted">
            <tr><th className={`text-left ${th}`}>Item / expense{star}</th><th className={`text-left ${th}`}>Tally group{star}</th>
              <th className={`text-right ${th}`}>{included ? 'Amount with GST' : 'Amount before GST'}{star}</th><th className={`text-left ${th}`}>GST</th>
              <th className={`text-right ${th}`}>{gstKind === 'inter' ? 'IGST ₹' : 'CGST ₹ / SGST ₹'}</th><th /></tr>
          </thead>
          <tbody>
            {lines.map((l, i) => (
              <tr key={i} data-testid="bill-line">
                <td className="pr-1.5 py-1 min-w-[115px]"><input list="bill-line-items" aria-label={`Line ${i + 1} item`} value={l.item} onChange={(e) => set(i, 'item', e.target.value)} placeholder="e.g. Steel rods" className={cell} /></td>
                <td className="pr-1.5 py-1 min-w-[145px]">
                  <TypeOrPick aria-label={`Line ${i + 1} group`} value={l.group} onChange={(v) => set(i, 'group', v)} options={groups} placeholder="Pick or type a group" className={cell} />
                </td>
                <td className="pr-1.5 py-1 w-28"><input type="number" min="0.01" step="0.01" aria-label={`Line ${i + 1} amount`} value={l.amount} onChange={(e) => set(i, 'amount', e.target.value)} placeholder="0.00" className={`${cell} text-right font-mono font-bold`} /></td>
                <td className="pr-1.5 py-1 w-24 min-w-[88px]">
                  {l.customRate ? (
                    <div className="flex items-center gap-1">
                      <input autoFocus type="number" min="0" max="100" step="0.01" aria-label={`Line ${i + 1} GST`} value={l.rate} onChange={(e) => set(i, 'rate', e.target.value)} placeholder="%" className={`${cell} text-right font-mono`}
                        onBlur={() => { if (!l.rate.trim()) change(i, { customRate: false, rate: '18' }); }} />
                      <span className="text-text-muted">%</span>
                      <button type="button" onClick={() => change(i, { customRate: false, rate: '18' })} aria-label={`Choose preset GST rate line ${i + 1}`}
                        className="p-0.5 rounded text-text-muted hover:text-text"><X className="w-3 h-3" /></button>
                    </div>
                  ) : (
                    <select aria-label={`Line ${i + 1} GST`} value={l.rate} className={cell}
                      onChange={(e) => (e.target.value === CUSTOM_RATE ? change(i, { customRate: true, rate: '' }) : set(i, 'rate', e.target.value))}>
                      {GST_RATES.map((r) => <option key={r} value={r}>{r === '0' ? 'None' : `${r}%`}</option>)}
                      <option value={CUSTOM_RATE}>Other %...</option>
                    </select>)}
                </td>
                <td className={`pr-1.5 py-1 ${gstKind === 'inter' ? 'w-24 min-w-[90px]' : 'w-44 min-w-[160px]'}`}>
                  {(parseFloat(l.rate) || 0) > 0 && (parseFloat(l.amount) || 0) > 0
                    ? <GstBoxes key={gstKind} compact label={`Line ${i + 1}`} kind={gstKind} gst={lineParts(l, included).gst} onType={(g) => onChange(lines.map((x, j) => (j === i ? { ...x, gstTyped: g } : x)))} />
                    : <span className="block text-right text-text-muted">-</span>}
                </td>
                <td className="py-1 w-8">
                  <button type="button" onClick={() => onChange(lines.filter((_, j) => j !== i))} disabled={lines.length <= 2} aria-label={`Remove line ${i + 1}`}
                    className="p-1.5 rounded text-text-muted hover:text-error hover:bg-surface-raised disabled:opacity-30"><Trash2 className="w-3.5 h-3.5" /></button></td>
              </tr>))}
          </tbody>
        </table>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button type="button" onClick={() => onChange([...lines, emptyLine(lines[lines.length - 1]?.group)])} disabled={lines.length >= 50}
          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-primary/40 text-primary text-xs font-bold hover:bg-primary/10 disabled:opacity-50">
          <Plus className="w-3.5 h-3.5" /> Add a line</button>
        <div className="text-xs text-text-muted" data-testid="bill-lines-total">
          {inr(t.base)} + GST {inr(t.gst)} = <b className="text-text font-mono">{inr(t.total)}</b></div>
      </div>
    </div>
  );
};
