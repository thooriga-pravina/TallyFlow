import React, { useState } from 'react';
import { splitGst } from '../../utils/gst';

/** The GST of one line as the bill shows it: CGST + SGST (same state, always the same amount) or IGST (other state).
 * It is filled from the GST %; the user can type the printed amount when it differs by a few paise. */
export const GstBoxes: React.FC<{
  kind: 'intra' | 'inter';
  gst: number;                              // the line's GST now (worked out, or typed earlier)
  onType: (gst: number | null) => void;     // the line's GST as typed; null: back to the worked-out amount
  label?: string;                           // "Line 2" when there are several lines
  compact?: boolean;
}> = ({ kind, gst, onType, label = '', compact }) => {
  const [draft, setDraft] = useState<{ name: string; text: string } | null>(null);
  const [cgst, sgst] = splitGst(gst);
  const boxes: [string, number][] = kind === 'inter' ? [['IGST', gst]] : [['CGST', cgst], ['SGST', sgst]];
  const type = (name: string, text: string) => {
    setDraft({ name, text });
    const v = parseFloat(text);
    onType(text.trim() === '' || !(v >= 0) ? null : Math.round(v * (name === 'IGST' ? 100 : 200)) / 100);
  };
  return (
    <div className="flex gap-2">
      {boxes.map(([name, value]) => (
        <label key={name} className="flex-1 min-w-0">
          <span className={compact ? 'sr-only' : 'block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1'}>{name} ₹</span>
          <input type="number" min="0" step="0.01" aria-label={`${label ? `${label} ` : ''}${name} amount`} title={`${name} as printed on the bill`}
            // the box being typed in keeps the typed text; its partner follows it
            value={draft?.name === name ? draft.text : value.toFixed(2)}
            onChange={(e) => type(name, e.target.value)} onBlur={() => setDraft(null)}
            className="w-full min-w-0 bg-background border border-border text-text text-xs font-mono font-bold text-right rounded py-2 px-2 focus:outline-none focus:border-primary" />
        </label>
      ))}
    </div>
  );
};

/** A typed GST may differ from amount x rate by rounding only. '' when fine. */
export const gstDiffers = (typed: number, worked: number, what = 'GST'): string =>
  Math.abs(typed - worked) > 1 ? `${what} ₹${typed.toFixed(2)} does not fit the GST %: it works out to ₹${worked.toFixed(2)}.` : '';
