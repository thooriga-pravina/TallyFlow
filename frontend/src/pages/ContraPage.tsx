import React, { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import { ArrowLeftRight, Trash2 } from 'lucide-react';
import { useToast } from '../context/ToastContext';
import { useCompanies, useTallyOnline } from '../components/Common/useCompanies';
import { CompanyOptions } from '../components/Common/CompanyOptions';
import { PageHeader } from '../components/Common/PageHeader';
import { ConfirmDeleteModal } from '../components/Customers/ConfirmDeleteModal';
import { apiError } from '../utils/customerChanges';
import { formatDisplayDate, formatINR } from '../utils/formatters';
import { api } from '../services/api';

type Kind = 'deposit' | 'withdraw' | 'transfer';
const TABS: { key: Kind; label: string; from: 'cash' | 'bank'; to: 'cash' | 'bank' }[] = [
  { key: 'deposit', label: 'Cash Deposit', from: 'cash', to: 'bank' },
  { key: 'withdraw', label: 'Cash Withdrawal', from: 'bank', to: 'cash' },
  { key: 'transfer', label: 'Bank Transfer', from: 'bank', to: 'bank' },
];

interface Entry { id: string; date: string; from_account: string; to_account: string; amount: number; reference: string; note: string; undone: boolean }
interface Data { accounts: { bank: string[]; cash: string[] }; items: Entry[] }

const today = () => { const d = new Date(); return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10); };
const BOX = 'w-full bg-background border border-border rounded-lg px-3 py-2 text-sm text-text focus:outline-none focus:border-primary';

export const ContraPage: React.FC = () => {
  const [params, setParams] = useSearchParams();
  const tab = TABS.find((t) => t.key === params.get('tab')) || TABS[0];
  const { companies, company, setCompany } = useCompanies();
  const tallyOnline = useTallyOnline();
  const { success } = useToast();
  const qc = useQueryClient();
  const [date, setDate] = useState(today);
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [amount, setAmount] = useState('');
  const [reference, setReference] = useState('');
  const [note, setNote] = useState('');
  const [problem, setProblem] = useState('');
  const [saving, setSaving] = useState(false);
  const [removing, setRemoving] = useState<Entry | null>(null);

  const q = useQuery<Data>({
    queryKey: ['contra', company, tab.key],
    queryFn: async () => (await api.get('/contra', { params: { company, kind: tab.key } })).data,
    enabled: !!company,
  });
  const fromList = q.data?.accounts[tab.from] || [];
  const source = fromList.includes(from) ? from : fromList[0] || '';
  const toList = (q.data?.accounts[tab.to] || []).filter((x) => x !== source);
  const target = toList.includes(to) ? to : toList[0] || '';
  const needs = q.data && (!fromList.length || !toList.length)
    ? (tab.key === 'transfer' ? 'A bank transfer needs two bank accounts in Tally.' : 'This needs a cash account and a bank account in Tally.') : '';

  const openTab = (key: Kind) => { setParams({ tab: key }); setFrom(''); setTo(''); setProblem(''); };
  const refresh = () => qc.invalidateQueries({ queryKey: ['contra'] });

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    const value = parseFloat(amount);
    if (!(value > 0)) { setProblem('Type the amount.'); return; }
    setSaving(true); setProblem('');
    try {
      const r = await api.post('/contra', { company, kind: tab.key, date, from_account: source, to_account: target, amount: value, reference, note }, { timeout: 180000 });
      success(r.data.message);
      setAmount(''); setReference(''); setNote('');
      refresh();
    } catch (err) {
      setProblem(apiError(err, 'It could not be done. Try again.'));
    } finally {
      setSaving(false);
    }
  };

  const remove = async (reason: string) => {
    if (!removing) return;
    setSaving(true); setProblem('');
    try {
      const r = await api.delete(`/contra/${removing.id}`, { data: { company, reason }, timeout: 180000 });
      success(r.data.message);
      setRemoving(null);
      refresh();
    } catch (err) {
      setProblem(apiError(err, 'It could not be done. Try again.'));
    } finally {
      setSaving(false);
    }
  };

  const select = (label: string, value: string, list: string[], set: (v: string) => void) => (
    <label className="block">
      <span className="block text-xs font-semibold text-text-muted mb-1">{label}</span>
      <select aria-label={label} value={value} onChange={(e) => set(e.target.value)} className={BOX}>
        {list.map((x) => <option key={x} value={x}>{x}</option>)}
      </select>
    </label>
  );

  return (
    <div className="space-y-4 max-w-4xl">
      <PageHeader compact icon={ArrowLeftRight} title="Contra" subtitle="Money moving between your own cash and bank accounts" />
      <div role="tablist" aria-label="Kind of contra" className="flex gap-1 border-b border-border">
        {TABS.map((t) => (
          <button key={t.key} type="button" role="tab" aria-selected={t.key === tab.key} onClick={() => openTab(t.key)}
            className={`px-4 py-2 text-sm font-bold border-b-2 -mb-px ${t.key === tab.key ? 'border-primary text-primary' : 'border-transparent text-text-muted hover:text-text'}`}>
            {t.label}</button>
        ))}
      </div>

      <form onSubmit={save} className="rounded-xl border border-border bg-surface p-5 grid sm:grid-cols-2 gap-4">
        <label className="block">
          <span className="block text-xs font-semibold text-text-muted mb-1">Company</span>
          <select aria-label="Company" value={company} onChange={(e) => { setCompany(e.target.value); setFrom(''); setTo(''); }} className={BOX}>
            <CompanyOptions companies={companies} />
          </select>
        </label>
        <label className="block">
          <span className="block text-xs font-semibold text-text-muted mb-1">Date</span>
          <input type="date" aria-label="Date" value={date} onChange={(e) => setDate(e.target.value)} required className={BOX} />
        </label>
        {select('From', source, fromList, setFrom)}
        {select('To', target, toList, setTo)}
        <label className="block">
          <span className="block text-xs font-semibold text-text-muted mb-1">Amount (₹)</span>
          <input type="number" min="0" step="0.01" aria-label="Amount" value={amount} onChange={(e) => setAmount(e.target.value)} className={`${BOX} font-mono text-right`} />
        </label>
        <label className="block">
          <span className="block text-xs font-semibold text-text-muted mb-1">Reference (cheque / UTR / slip number)</span>
          <input aria-label="Reference" value={reference} maxLength={60} onChange={(e) => setReference(e.target.value)} className={BOX} />
        </label>
        <label className="block sm:col-span-2">
          <span className="block text-xs font-semibold text-text-muted mb-1">Note</span>
          <input aria-label="Note" value={note} maxLength={200} onChange={(e) => setNote(e.target.value)} className={BOX} />
        </label>
        {needs && <p className="sm:col-span-2 text-sm text-warn">{needs}</p>}
        {problem && !removing && <p role="alert" className="sm:col-span-2 text-sm text-error">{problem}</p>}
        <div className="sm:col-span-2 flex justify-end">
          <button type="submit" disabled={saving || !!needs || !source || !target || tallyOnline === false}
            className="px-5 py-2.5 rounded-lg bg-primary hover:bg-primary-hover text-white text-sm font-bold disabled:opacity-50">
            {saving ? 'Saving...' : `Save ${tab.label}`}</button>
        </div>
      </form>

      <section aria-label="Recent entries" className="rounded-xl border border-border bg-surface p-5 text-sm">
        <h3 className="font-bold text-text mb-2">Recent: {tab.label}</h3>
        {!q.data?.items.length && <p className="text-text-muted">{q.isFetching ? 'Loading...' : 'None yet.'}</p>}
        <ul className="divide-y divide-border">
          {(q.data?.items || []).map((r) => (
            <li key={r.id} className="py-2 flex items-center justify-between gap-3">
              <span className="min-w-0">
                <span className={`block font-semibold text-text truncate ${r.undone ? 'line-through opacity-60' : ''}`}>{r.from_account} → {r.to_account}</span>
                <span className="text-xs text-text-muted">{formatDisplayDate(r.date)}{r.reference ? ` · ${r.reference}` : ''}{r.note ? ` · ${r.note}` : ''}{r.undone ? ' · deleted' : ''}</span>
              </span>
              <span className="flex items-center gap-3 shrink-0">
                <span className="font-mono font-bold text-text">{formatINR(r.amount)}</span>
                {!r.undone && (
                  <button type="button" aria-label={`Delete ${r.from_account} to ${r.to_account} ${r.amount}`} onClick={() => { setProblem(''); setRemoving(r); }}
                    className="p-1.5 rounded-lg border border-border text-text-muted hover:text-error"><Trash2 className="w-3.5 h-3.5" /></button>
                )}
              </span>
            </li>
          ))}
        </ul>
      </section>

      {removing && (
        <ConfirmDeleteModal title="Delete contra entry" busy={saving} error={problem} onConfirm={remove} onClose={() => { setRemoving(null); setProblem(''); }}>
          {formatINR(removing.amount)} from {removing.from_account} to {removing.to_account} will be deleted from Tally.
        </ConfirmDeleteModal>
      )}
    </div>
  );
};
