import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';

const post = vi.fn((..._a: unknown[]) => Promise.resolve({ data: { success: true } }));
vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ selectedCompany: 'PK', setSelectedCompany: () => {}, hasPermission: () => true }) }));
vi.mock('../context/ToastContext', () => ({ useToast: () => ({ success: vi.fn(), error: vi.fn(), addToast: vi.fn() }) }));
vi.mock('../components/Attachments/attachments', async (orig) => ({ ...(await orig<object>()), uploadFiles: vi.fn(), useRefreshAttachments: () => () => {} }));
vi.mock('../services/api', () => {
  const bill = (vendor: string, ref: string, amount: number) => ({ company: 'PK', vendor, ref, date: '20261201', amount, original_amount: amount, item: 'x', group: 'Sundry Creditors', pending: false });
  const bills = [bill('Other Co', '32642', 99), { ...bill('Sri Traders', '32642', 5000), gross_amount: 5500, tds_amount: 500, tds_section: '194C' }, bill('Sri Traders', '32650', 3000), bill('Sri Traders', '32661', 7000)];
  const get = (url: string) => Promise.resolve({
    data: url === '/companies' ? ['PK'] : url.startsWith('/masters') ? { company: 'PK', vendors: [], items: [], banks: ['Canara Bank'], bank_ledgers: ['Canara Bank'], cash_ledgers: ['Cash'] }
      : url.startsWith('/bills/unpaid') ? { items: bills, total: 4 } : {},
  });
  const api = { get, post: (...a: unknown[]) => post(...a), put: vi.fn(), delete: vi.fn() };
  return { api, default: api };
});

import { PayBillPage } from '../pages/PayBillPage';

const amountBox = () => screen.getByPlaceholderText('0.00') as HTMLInputElement;
const tick = (ref: string) => fireEvent.click(screen.getByRole('checkbox', { name: new RegExp(`#${ref}`) }));

describe('Pay a Bill: choose the supplier, then tick the bills', () => {
  it('lists only that supplier\'s bills and pays the ticked ones by one payment', async () => {
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><PayBillPage /></MemoryRouter></QueryClientProvider>);
    await waitFor(() => expect(screen.getAllByText('Sri Traders').length).toBeGreaterThan(0));
    fireEvent.change(screen.getByPlaceholderText('Supplier name'), { target: { value: 'sri traders' } });
    expect(screen.getByTestId('bill-picker').textContent).toContain('Unpaid bills (3)');

    expect(screen.getAllByTestId('tds-note')).toHaveLength(1);   // only the bill that had TDS
    expect(screen.getByTestId('tds-note').textContent).toBe('Bill ₹5,500.00 − TDS ₹500.00 already deducted (194C) = ₹5,000.00. No TDS on this payment.');
    tick('32642');
    expect(amountBox().value).toBe('5000');                       // this supplier's 32642, not the other one's
    expect(amountBox().readOnly).toBe(false);
    tick('32650');
    expect(amountBox().value).toBe('8000');
    expect(amountBox().readOnly).toBe(true);
    expect(screen.getByTestId('picked-total').textContent).toContain('2 bills ticked');
    fireEvent.change(screen.getByLabelText('Amount to pay on bill 32650'), { target: { value: '1000' } });
    expect(amountBox().value).toBe('6000');
    expect(screen.getByTestId('preview-bills').textContent).toContain('#32650');

    fireEvent.change(screen.getByPlaceholderText(/12-char UTR/), { target: { value: '123456789012' } });
    fireEvent.submit(amountBox().closest('form')!);
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({ vendor: 'Sri Traders', amount: 6000, bills: [{ ref: '32642', amount: 5000 }, { ref: '32650', amount: 1000 }] });
  });
});
