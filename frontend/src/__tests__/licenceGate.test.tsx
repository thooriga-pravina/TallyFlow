import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { LicenceGate } from '../components/Common/LicenceGate';
import api from '../services/api';

const logout = vi.fn();
vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ logout }) }));
vi.mock('../services/api', () => ({ default: { get: vi.fn() } }));

const get = api.get as unknown as ReturnType<typeof vi.fn>;
const answer = (blocked: boolean) => ({ data: { blocked, message: 'Your TallyPrime is running in Educational mode.' } });
const open = () => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <LicenceGate><p>the app</p></LicenceGate>
  </QueryClientProvider>);

describe('licensed TallyPrime only', () => {
  beforeEach(() => { get.mockReset(); logout.mockReset(); });

  it('shows the app with a licensed Tally', async () => {
    get.mockResolvedValue(answer(false));
    open();
    expect(await screen.findByText('the app')).toBeTruthy();
  });

  it('replaces the app in Educational mode, and Check again opens it', async () => {
    get.mockResolvedValueOnce(answer(true)).mockResolvedValue(answer(false));
    open();
    expect(await screen.findByText('Licensed TallyPrime required')).toBeTruthy();
    expect(screen.queryByText('the app')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await waitFor(() => expect(screen.getByText('the app')).toBeTruthy());
  });

  it('lets the user sign out', async () => {
    get.mockResolvedValue(answer(true));
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }));
    expect(logout).toHaveBeenCalled();
  });
});
