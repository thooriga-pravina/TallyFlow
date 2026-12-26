import React, { useState } from 'react';
import { splitGst } from '../../utils/gst';

/** The CGST, SGST and IGST cells of one imported line. Either CGST + SGST (kept the same) or IGST: the other side is locked. */
export const ImportGstCells: React.FC<{
  line: number; kind: 'intra' | 'inter'; gst: number;
  /** A wrong row: the figures as written in the file, shown until one of them is corrected. */
  asTyped?: Record<string, number | null>;
  onType: (kind: 'intra' | 'inter', gst: number | null) => void;
}> = ({ line, kind, gst, asTyped, onType }) => {
  const [draft, setDraft] = useState<{ name: string; text: string } | null>(null);
  const [c, s] = splitGst(gst);
  const worked: Record<string, number> = { CGST: kind === 'intra' ? c : 0, SGST: kind === 'intra' ? s : 0, IGST: kind === 'inter' ? gst : 0 };
  return (<>
    {['CGST', 'SGST', 'IGST'].map((name) => {
      const inter = name === 'IGST';
      const locked = !asTyped && gst > 0 && inter !== (kind === 'inter');
      return (
        <td key={name} className="pr-2 py-1 w-24">
          <input type="number" min="0" step="0.01" aria-label={`Line ${line} ${name}`} disabled={locked} placeholder={name}
            title={locked ? (inter ? 'Clear CGST and SGST to enter IGST' : 'Clear IGST to enter CGST and SGST') : undefined}
            value={draft?.name === name ? draft.text : (asTyped ? asTyped[name] : worked[name]) || ''}
            onChange={(e) => {
              setDraft({ name, text: e.target.value });
              const v = parseFloat(e.target.value);
              onType(inter ? 'inter' : 'intra', v > 0 ? Math.round(v * (inter ? 100 : 200)) / 100 : null);
            }}
            onBlur={() => setDraft(null)}
            className="w-full bg-background border border-border text-text text-sm font-mono text-right rounded-lg px-2 py-2 disabled:opacity-40 focus:outline-none focus:border-primary" />
        </td>);
    })}
  </>);
};
