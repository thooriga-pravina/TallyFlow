import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { PartyGstin } from '../components/Gst/PartyGstin';
import { gstinOf, gstinProblem } from '../utils/gstin';
import { api } from '../services/api';

vi.mock('../services/api', () => ({ api: { put: vi.fn() } }));
vi.mock('../context/ToastContext', () => ({ useToast: () => ({ success: vi.fn(), error: vi.fn() }) }));

const GOOD = '27AAPFU0939F1ZV';
const base = { company: 'Co', party: 'Blue Star', exists: true, saved: '', value: '', onChange: vi.fn(), onSaved: vi.fn() };

describe('GST number', () => {
  it('checks the number and finds a party by name in any case', () => {
    expect(gstinProblem(GOOD.toLowerCase())).toBe('');
    expect(gstinProblem('27AAPFU0939F1ZX')).toContain('typing mistake');
    expect(gstinProblem('123')).toContain('15 characters');
    expect(gstinOf({ 'Blue Star': GOOD }, ' blue star ')).toBe(GOOD);
  });

  it('adds a number to an existing party and saves it in Tally', async () => {
    vi.mocked(api.put).mockResolvedValue({ data: { message: 'saved' } });
    const onSaved = vi.fn();
    render(<PartyGstin {...base} onSaved={onSaved} />);
    expect(screen.getByText('Not added')).toBeTruthy();
    fireEvent.click(screen.getByText('Add GST number'));
    fireEvent.change(screen.getByLabelText('GST number'), { target: { value: GOOD.toLowerCase() } });
    fireEvent.click(screen.getByText('Save'));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(api.put).toHaveBeenCalledWith('/masters/gstin', { company: 'Co', party: 'Blue Star', gstin: GOOD });
  });

  it('only collects the number of a new party, to go with the voucher', () => {
    const onChange = vi.fn();
    render(<PartyGstin {...base} exists={false} onChange={onChange} />);
    fireEvent.change(screen.getByLabelText('GST number'), { target: { value: '27aa' } });
    expect(onChange).toHaveBeenCalledWith('27AA');
    expect(screen.queryByText('Save')).toBeNull();
  });
});
