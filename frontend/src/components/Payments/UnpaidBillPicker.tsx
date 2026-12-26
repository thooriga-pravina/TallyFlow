import React, { useState } from 'react';
import { BillItem } from '../../types';
import { formatINR, formatDisplayDate } from '../../utils/formatters';

/** Why the amount is less than the invoice: TDS was deducted when the bill was entered, so the payment deducts nothing. */
export const TdsNote: React.FC<{ bill: BillItem }> = ({ bill }) => {
  const tds = bill.tds_amount ?? 0;
  if (!(tds > 0)) return null;
  const gross = bill.gross_amount ?? 0;
  const net = bill.original_amount || bill.amount;
  const deducted = Math.abs(gross - tds - net) < 0.01;   // false when the company pays the TDS on top (gross-up)
  return (
    <p className="text-2xs text-text-muted" data-testid="tds-note">
      {deducted
        ? <>Bill {formatINR(gross)} − <b className="text-text">TDS {formatINR(tds)} already deducted</b>{bill.tds_section ? ` (${bill.tds_section})` : ''} = {formatINR(net)}</>
        : <><b className="text-text">TDS {formatINR(tds)} already entered on the bill</b>{bill.tds_section ? ` (${bill.tds_section})` : ''}</>}
      . No TDS on this payment.
    </p>
  );
};

/** One supplier's unpaid bills with tick boxes: tick one to pay it, tick several to pay them by one payment.
 * The list scrolls, so the page does not grow with the number of bills. */
export const UnpaidBillPicker: React.FC<{
  bills: BillItem[];
  picks: Record<string, string>;   // ticked bill number -> amount to pay on it
  onToggle: (bill: BillItem) => void;
  onAmount: (ref: string, value: string) => void;
}> = ({ bills, picks, onToggle, onAmount }) => {
  const [search, setSearch] = useState('');
  const q = search.replace(/[\s#]/g, '').toLowerCase();
  const oldestFirst = [...bills].sort((a, b) => a.date.localeCompare(b.date) || a.ref.localeCompare(b.ref, undefined, { numeric: true }));
  const shown = q ? oldestFirst.filter((b) => b.ref.replace(/\s/g, '').toLowerCase().includes(q)) : oldestFirst;
  const count = Object.keys(picks).length;
  const total = Object.values(picks).reduce((sum, v) => sum + (parseFloat(v) || 0), 0);

  return (
    <div className="border border-border rounded-lg overflow-hidden" data-testid="bill-picker">
      <div className="flex items-center justify-between gap-2 px-3 py-1.5 bg-surface-raised border-b border-border">
        <span className="text-2xs uppercase tracking-wider text-text-muted font-bold">Unpaid bills ({bills.length}): tick one or more</span>
        {bills.length > 5 && (
          <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search bill no."
            aria-label="Search bill number" onKeyDown={(e) => { if (e.key === 'Enter') e.preventDefault(); }}
            className="w-36 bg-background border border-border text-text text-2xs rounded px-2 py-1 focus:outline-none focus:border-primary" />
        )}
      </div>
      <div className="max-h-44 overflow-y-auto">
        {shown.map((b) => {
          const on = b.ref in picks;
          return (
            <div key={b.ref} className={`px-3 py-1.5 border-b border-border/50 ${on ? 'bg-primary/10' : ''}`}>
            <div className="flex items-center gap-2 text-xs">
              <label className="flex items-center gap-2 flex-1 min-w-0 cursor-pointer">
                <input type="checkbox" checked={on} onChange={() => onToggle(b)} />
                <span className="font-mono font-bold text-text">#{b.ref}</span>
                <span className="text-2xs text-text-muted">{formatDisplayDate(b.date)}</span>
                {b.pending && <span className="text-3xs text-warn font-bold">Not in Tally yet</span>}
              </label>
              <span className="font-mono text-text">{formatINR(b.amount)}</span>
              <input type="number" step="0.01" min="0.01" max={b.amount} disabled={!on} value={on ? picks[b.ref] : ''}
                onChange={(e) => onAmount(b.ref, e.target.value)} placeholder="pay" aria-label={`Amount to pay on bill ${b.ref}`}
                className="w-28 bg-background border border-border text-text text-xs font-mono text-right rounded px-2 py-1 disabled:opacity-40 focus:outline-none focus:border-primary" />
            </div>
            <TdsNote bill={b} />
            </div>
          );
        })}
        {shown.length === 0 && <div className="px-3 py-3 text-center text-xs text-text-muted">No bill matches &quot;{search}&quot;.</div>}
      </div>
      <div className="flex justify-between px-3 py-1.5 bg-surface-raised text-xs" data-testid="picked-total">
        <span className="text-text-muted">{count === 0 ? 'No bill ticked' : `${count} bill${count > 1 ? 's' : ''} ticked`}</span>
        <span className="font-mono font-bold text-success">{formatINR(total)}</span>
      </div>
    </div>
  );
};
