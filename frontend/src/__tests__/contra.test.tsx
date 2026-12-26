import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { ContraPage } from '../pages/ContraPage';
import api from '../services/api';

vi.mock('../services/api', () => { const api = { get: vi.fn(), post: vi.fn(), delete: vi.fn() }; return { default: api, api }; });
vi.mock('../context/ToastContext', () => ({ useToast: () => ({ success: vi.fn(), error: vi.fn() }) }));
vi.mock('../components/Common/useCompanies', () => ({
  useCompanies: () => ({ companies: ['Co'], company: 'Co', setCompany: vi.fn() }),
  useTallyOnline: () => true,
}));
vi.mock('../components/Common/CompanyOptions', () => ({ CompanyOptions: () => <option value="Co">Co</option> }));

const get = api.get as unknown as ReturnType<typeof vi.fn>;
const post = api.post as unknown as ReturnType<typeof vi.fn>;
const open = () => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter><ContraPage /></MemoryRouter>
  </QueryClientProvider>);
const value = (label: string) => (screen.getByLabelText(label) as HTMLSelectElement).value;

describe('Contra screen', () => {
  beforeEach(() => {
    get.mockReset(); post.mockReset();
    get.mockResolvedValue({ data: { accounts: { bank: ['HDFC', 'SBI'], cash: ['Cash'] }, items: [] } });
    post.mockResolvedValue({ data: { message: 'saved' } });
  });

  it('each tab offers the right accounts and saves its own kind', async () => {
    open();
    await waitFor(() => expect(value('From')).toBe('Cash'));
    expect(value('To')).toBe('HDFC');
    fireEvent.click(screen.getByRole('tab', { name: 'Cash Withdrawal' }));
    await waitFor(() => expect(value('From')).toBe('HDFC'));
    expect(value('To')).toBe('Cash');
    fireEvent.click(screen.getByRole('tab', { name: 'Bank Transfer' }));
    await waitFor(() => expect(value('To')).toBe('SBI'));
    fireEvent.change(screen.getByLabelText('From'), { target: { value: 'SBI' } });
    expect(value('To')).toBe('HDFC');                       // never the same account on both sides
    fireEvent.change(screen.getByLabelText('Amount'), { target: { value: '250' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Bank Transfer' }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({ company: 'Co', kind: 'transfer', from_account: 'SBI', to_account: 'HDFC', amount: 250 });
  });

  it('asks for the amount first', async () => {
    open();
    await waitFor(() => expect(value('From')).toBe('Cash'));
    fireEvent.click(screen.getByRole('button', { name: 'Save Cash Deposit' }));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(post).not.toHaveBeenCalled();
  });
});
