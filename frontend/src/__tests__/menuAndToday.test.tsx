import React from 'react';
import '@testing-library/jest-dom';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const auth = { perms: new Set<string>(), admin: false, tdsOn: false, pending: { total_open: 0, failed: 0 } };
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ hasPermission: (p: string) => auth.admin || auth.perms.has(p), isAdmin: () => auth.admin, selectedCompany: 'QA Co', user: { full_name: 'Test User' }, setSelectedCompany: () => {} }),
}));
vi.mock('../components/Tds/useTds', () => ({ useTdsSettings: () => ({ data: { enabled: auth.tdsOn } }) }));
vi.mock('../components/Pending/usePending', () => ({ useCanUsePending: () => auth.admin || auth.perms.has('pending'), usePendingSummary: () => ({ data: auth.pending }) }));
vi.mock('../components/Common/useCompanies', () => ({
  useCompanies: () => ({ companies: ['QA Co'], company: 'QA Co', setCompany: () => {} }), useTallyOnline: () => true,
}));
vi.mock('../services/api', () => {
  const get = (url: string) => {
    if (url === '/reports/to-pay') return Promise.resolve({ data: { as_of: null, totals: { total: 9000, late: 6150, week: 3360, government: 3486, late_count: 2, count: 4 },
      items: [{ id: 'b1', kind: 'bill', party: 'Blue Star', what: 'Bill B-1', due_date: '2026-12-01', days_to_due: 0, status: 'week', amount: 260 },
              { id: 'b2', kind: 'bill', party: 'Old Supplier', what: 'Bill OLD-1', due_date: '2026-03-31', days_to_due: -245, status: 'late', amount: 6000 },
              { id: 'b3', kind: 'bill', party: 'Far Ltd', what: 'Bill F-1', due_date: '2027-03-01', days_to_due: 90, status: 'later', amount: 900 },
              { id: 'tds|2026-11', kind: 'tds', party: 'Government', what: 'TDS deducted in Nov 2026', due_date: '2026-12-07', days_to_due: 5, status: 'week', amount: 3486 }] } });
    if (url === '/customers/unpaid') return Promise.resolve({ data: { total: 171250, count: 5, late_total: 165000, late_count: 2 } });
    if (url === '/tds/suppliers') return Promise.resolve({ data: { missing_pan: 2 } });
    if (url === '/banking/accounts') return Promise.resolve({ data: { accounts: [{ bank_ledger: 'Canara Bank', reconciled_to: '2020-10-31', open: [] }, { bank_ledger: 'Axis Bank', reconciled_to: '2999-12-31', open: [] }] } });
    if (url === '/masters') return Promise.resolve({ data: { bank_balances: { 'Canara Bank': 58410, 'Canara OD': -12000 }, cash_balances: { Cash: 1500 }, as_of: null } });
    return Promise.resolve({ data: {} });
  };
  return { api: { get }, default: { get } };
});

import { Sidebar } from '../components/Layout/Sidebar';
import { TodayPage } from '../pages/TodayPage';

const wrap = (ui: React.ReactElement, path = '/') => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter></QueryClientProvider>,
);
const names = () => within(screen.getByRole('navigation', { name: 'Main menu' })).getAllByRole('link').map((a) => a.getAttribute('aria-label'));

describe('the grouped menu', () => {
  beforeEach(() => { auth.perms = new Set(); auth.admin = false; auth.tdsOn = false; auth.pending = { total_open: 0, failed: 0 }; });

  it('an administrator sees every group', () => {
    auth.admin = true; auth.tdsOn = true;
    wrap(<Sidebar rail={false} onToggle={() => {}} />);
    expect(names()).toEqual(['Today', 'Bill', 'Payment', 'Invoice', 'Receipt', 'Contra', 'Journal', 'Import from Excel', 'What to pay', 'What to collect', 'Supplier statements', 'Customer statements', 'Bank reconciliation', 'TDS', 'GST', 'Bills & payments', 'Profit & Loss', 'Trial Balance', 'Balance Sheet', 'Pending', 'Audit log']);
    ['Enter', 'Money', 'Tax', 'Reports', 'Admin'].forEach((g) => expect(screen.getByText(g)).toBeTruthy());
  });

  it('shows each person only what their permissions allow, and no empty group', () => {
    auth.perms = new Set(['add_invoice', 'customers']);
    wrap(<Sidebar rail={false} onToggle={() => {}} />);
    expect(names()).toEqual(['Today', 'Invoice', 'Import from Excel', 'What to collect', 'Customer statements']);
    expect(names()).not.toContain('Journal');
    expect(screen.queryByText('Tax')).toBeNull();
    expect(screen.queryByText('Admin')).toBeNull();
    expect(screen.queryByText('Reports')).toBeNull();
  });

  it('keeps TDS hidden until TDS is switched on for the company', () => {
    auth.perms = new Set(['reports', 'all_suppliers']);
    wrap(<Sidebar rail={false} onToggle={() => {}} />);
    expect(names()).not.toContain('TDS');
  });

  it('shows how many entries wait for Tally, and is a strip of icons in rail mode', () => {
    auth.perms = new Set(['pending']); auth.pending = { total_open: 3, failed: 1 };
    const view = wrap(<Sidebar rail={false} onToggle={() => {}} />);
    expect(screen.getByText('3')).toBeTruthy();
    view.unmount();
    wrap(<Sidebar rail onToggle={() => {}} />);
    expect(screen.getByTestId('sidebar').getAttribute('data-rail')).toBe('yes');
    expect(screen.queryByText('Pending')).toBeNull();                       // no words, only icons (with a tooltip)
    expect(screen.getByRole('link', { name: /Pending/ }) ).toBeTruthy();
  });
});

describe('the Today page', () => {
  beforeEach(() => { auth.perms = new Set(); auth.admin = true; auth.tdsOn = true; auth.pending = { total_open: 3, failed: 1 }; });

  it('shows the money to pay and collect, what is due, and what needs attention first', async () => {
    wrap(<TodayPage />);
    expect(await screen.findByText('₹6,150.00')).toBeTruthy();                  // late to pay
    expect(screen.getByText('₹3,360.00')).toBeTruthy();                         // to pay this week
    expect(screen.getAllByText('₹3,486.00').length).toBeGreaterThan(0);        // TDS due (card, and the TDS row in the list)
    expect(await screen.findByText('₹1,71,250.00')).toBeTruthy();               // to collect
    const due = within(screen.getByLabelText('Due in the next 7 days'));
    expect(due.getByText('Old Supplier')).toBeTruthy();
    expect(due.getByText('Blue Star')).toBeTruthy();
    expect(due.queryByText('Far Ltd')).toBeNull();                                      // later than 7 days: not on the home page
    const alert = await screen.findByTestId('today-alert');
    expect(alert.textContent).toContain('could not be posted');
    expect(alert.textContent).toContain('no valid PAN');
    const attention = within(screen.getByLabelText('Needs attention'));
    expect(attention.getByText(/2 entries are waiting for Tally/)).toBeTruthy();
  });

  it('shows the money in each bank and in cash as in Tally, an overdraft in red', async () => {
    wrap(<TodayPage />);
    const box = await screen.findByTestId('today-bank');
    const rows = within(box).getAllByTestId('today-bank-row').map((r) => r.textContent);
    expect(rows).toEqual(['Canara Bank ₹58,410.00', expect.stringContaining('Canara OD'), 'Cash ₹1,500.00']);
    expect(rows[1]).toContain('overdrawn');
  });

  it('reminds that a bank is not reconciled for last month, only to those who reconcile', async () => {
    wrap(<TodayPage />);
    const attention = within(await screen.findByLabelText('Needs attention'));
    expect(await attention.findByText(/Canara Bank is not reconciled for/)).toBeTruthy();       // Axis is reconciled: no reminder
    expect(attention.queryByText(/Axis Bank/)).toBeNull();
  });

  it('no reconciliation reminder without the permission', async () => {
    auth.admin = false; auth.perms = new Set(['reports']);
    wrap(<TodayPage />);
    await screen.findByTestId('today-bank');
    expect(screen.queryByText(/not reconciled for/)).toBeNull();
  });

  it('shows no bank line to someone who does not handle money', async () => {
    auth.admin = false; auth.perms = new Set(['customers']);
    wrap(<TodayPage />);
    await screen.findByText('₹1,71,250.00');                                          // the page has loaded
    expect(screen.queryByTestId('today-bank')).toBeNull();
  });

  it('says which figures are creditors (suppliers) and which are debtors (customers)', async () => {
    wrap(<TodayPage />);
    expect((await screen.findAllByText('Creditors')).length).toBe(2);               // late to pay, to pay this week
    expect(screen.getByText('Debtors')).toBeTruthy();                                // to collect
    expect(screen.getByText('Government')).toBeTruthy();                             // TDS
  });

  it('reminds that a month of TDS is due within a week, with a link to pay it', async () => {
    wrap(<TodayPage />);
    const attention = within(screen.getByLabelText('Needs attention'));
    expect(await attention.findByText('TDS of Nov 2026 (₹3,486.00) is due by 07-12-2026')).toBeTruthy();
    const pay = attention.getByRole('link', { name: 'Pay' });
    expect(pay.getAttribute('href')).toBe('/to-pay?view=government');
  });

  it('offers the four things people enter, each with its shortcut', () => {
    wrap(<TodayPage />);
    ['New bill', 'Pay a supplier', 'New invoice', 'Receive money'].forEach((t) => expect(screen.getByText(t)).toBeTruthy());
    ['F9', 'F5', 'F8', 'F6'].forEach((k) => expect(screen.getAllByText(k).length).toBeGreaterThan(0));
  });

  it('shows a person only the cards they may see', async () => {
    auth.admin = false; auth.perms = new Set(['add_invoice']); auth.pending = { total_open: 0, failed: 0 };
    wrap(<TodayPage />);
    expect(screen.getByText('New invoice')).toBeTruthy();
    expect(screen.queryByText('New bill')).toBeNull();
    expect(screen.queryByText('Late to pay')).toBeNull();
    expect(screen.queryByText('To collect')).toBeNull();
    expect(screen.getByText('Nothing needs you right now.')).toBeTruthy();
  });
});
