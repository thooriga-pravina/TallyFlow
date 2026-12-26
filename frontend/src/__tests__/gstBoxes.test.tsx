import React, { useState } from 'react';
import { describe, it, expect } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { GstBoxes, gstDiffers } from '../components/Gst/GstBoxes';
import { ImportGstCells } from '../components/Gst/ImportGstCells';
import { lineParts, toPayload } from '../components/Bills/BillLines';
import { usualRate } from '../utils/gst';

const value = (name: string) => (screen.getByLabelText(name) as HTMLInputElement).value;

const Host = ({ kind }: { kind: 'intra' | 'inter' }) => {
  const [typed, setTyped] = useState<number | null>(null);
  return (<><GstBoxes kind={kind} gst={typed ?? 180} onType={setTyped} /><span data-testid="total">{typed ?? 180}</span></>);
};

const Cells = () => {
  const [g, setG] = useState<{ kind: 'intra' | 'inter'; gst: number }>({ kind: 'intra', gst: 0 });
  return <table><tbody><tr><ImportGstCells line={1} kind={g.kind} gst={g.gst} onType={(kind, gst) => setG({ kind, gst: gst || 0 })} /></tr></tbody></table>;
};

describe('CGST / SGST / IGST boxes', () => {
  it('same state shows CGST and SGST only; typing one gives the other the same amount', () => {
    render(<Host kind="intra" />);
    expect(screen.queryByLabelText('IGST amount')).toBeNull();
    expect([value('CGST amount'), value('SGST amount')]).toEqual(['90.00', '90.00']);
    fireEvent.change(screen.getByLabelText('CGST amount'), { target: { value: '90.5' } });
    expect([value('CGST amount'), value('SGST amount'), screen.getByTestId('total').textContent]).toEqual(['90.5', '90.50', '181']);
  });

  it('other state shows IGST only', () => {
    render(<Host kind="inter" />);
    expect(screen.queryByLabelText('CGST amount')).toBeNull();
    expect(value('IGST amount')).toBe('180.00');
  });

  it('in the import popup, one side locks the other', () => {
    render(<Cells />);
    fireEvent.change(screen.getByLabelText('Line 1 CGST'), { target: { value: '90' } });
    expect(value('Line 1 SGST')).toBe('90');
    expect((screen.getByLabelText('Line 1 IGST') as HTMLInputElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Line 1 CGST'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Line 1 IGST'), { target: { value: '180' } });
    expect((screen.getByLabelText('Line 1 CGST') as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByLabelText('Line 1 SGST') as HTMLInputElement).disabled).toBe(true);
  });

  it('a typed amount goes with the line and must fit the rate', () => {
    const line = { item: 'Rod', group: 'Fixed Assets', amount: '1000', rate: '18', gstTyped: 180.5 };
    expect(lineParts(line)).toEqual({ base: 1000, gst: 180.5 });
    expect(lineParts(line, true).base).toBe(819.5);
    expect(toPayload([line])[0]).toMatchObject({ amount: 1000, gst_amount: 180.5 });
    expect(gstDiffers(180.5, 180)).toBe('');
    expect(gstDiffers(190, 180)).toContain('does not fit');
    expect([usualRate(1000, 180), usualRate(10, 0.5), usualRate(1000, 75)]).toEqual([18, 5, 7.5]);
  });
});
