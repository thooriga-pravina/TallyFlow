import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowLeft, CheckCircle2, Clock, FileText, Pencil, Plus, Search, Trash2, WifiOff, X } from 'lucide-react';
import { api } from '../services/api';
import { useToast } from '../context/ToastContext';
import { useAuth } from '../context/AuthContext';
import { useCompanies } from '../components/Common/useCompanies';
import { formatINR } from '../utils/formatters';
import { apiError } from '../utils/customerChanges';
import { CompanyOptions } from '../components/Common/CompanyOptions';
import { NewCompanyButton } from '../components/Common/NewCompanyButton';
import { PageHeader } from '../components/Common/PageHeader';
import { GroupTag, groupFor } from '../components/Common/GroupTag';
import { MASTER_LEDGERS, masterGroupOf } from '../utils/masterLedgers';
import { TypeOrPick } from '../components/Common/TypeOrPick';
import { AttachmentPicker } from '../components/Attachments/AttachmentPicker';
import { uploadFiles, useRefreshAttachments } from '../components/Attachments/attachments';
import { PartyGstin } from '../components/Gst/PartyGstin';
import { GstBoxes, gstDiffers } from '../components/Gst/GstBoxes';
import { cleanGstin, gstinOf, gstinProblem } from '../utils/gstin';

interface Setup {
  next_invoice_no: string; customers: string[]; customer_groups: string[]; income_ledgers: string[];
  gst_rates: number[]; credit_days: { default: number; suppliers: Record<string, number> };
  income_groups?: string[]; all_groups?: string[]; ledger_groups?: Record<string, string>; group_of_customer?: Record<string, string>;
  prefix?: string; offline?: boolean; as_of?: string | null; gstin?: Record<string, string>;
}

/** One line of the invoice. rate: '' = no GST, a preset ('18'), or 'custom' with customRate. */
interface Line { id: number; ledger: string; group: string; description: string; amount: string; rate: string; customRate: string; gstTyped?: number | null }
const MAX_LINES = 50;
const r2 = (x: number) => Math.round(x * 100) / 100;
let lineSeq = 1;
const INCOME_GROUPS = ['Sales Accounts', 'Direct Incomes', 'Indirect Incomes'];
const newLine = (ledger = ''): Line => ({ id: lineSeq++, ledger, group: 'Sales Accounts', description: '', amount: '', rate: '', customRate: '' });
const lineRate = (l: Line) => (l.rate === 'custom' ? parseFloat(l.customRate) || 0 : parseFloat(l.rate) || 0);

const seg = (on: boolean) => `px-3 py-1.5 ${on ? 'bg-primary text-white' : 'text-text-muted hover:text-text hover:bg-surface-raised'}`;
const segBox = 'flex rounded-lg border border-border overflow-hidden text-2xs font-bold';
const today = () => new Date().toISOString().slice(0, 10);
const input = 'w-full bg-background border border-border text-text text-sm rounded-lg px-3 py-2.5 focus:outline-none focus:border-primary focus:ring-2 focus:ring-primary/20 transition';
const lbl = 'block text-xs font-semibold text-text-muted mb-1.5';
const norm = (s: string) => s.trim().replace(/\s+/g, ' ').toLowerCase();
const remembered = (key: string) => { try { return localStorage.getItem(key) || ''; } catch { return ''; } };
const remember = (key: string, v: string) => { try { localStorage.setItem(key, v); } catch { /* not important */ } };
// What a new line starts with: a sales ledger, never just the first name in the alphabet ("Bank Interest").
const usualSalesLedger = (names: string[]) => names.find((n) => /\bsales?\b/i.test(n)) || names.find((n) => !/interest|discount|round|dividend/i.test(n)) || 'Sales';

export const AddInvoicePage: React.FC = () => {
  const { companies, company, setCompany } = useCompanies();
  const { hasPermission } = useAuth();
  const { success } = useToast();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [sp] = useSearchParams();
  // Edit mode: ?edit=<invoice>&customer=<name>&company=<company> changes an invoice in Tally (nothing received against it);
  // ?pending=<id> changes an invoice that is still waiting in Pending.
  const editRef = sp.get('edit') || '';
  const pendingId = sp.get('pending') || '';
  const editMode = !!editRef || !!pendingId;
  const [loadError, setLoadError] = useState('');
  const [loaded, setLoaded] = useState(!editMode);
  const [date, setDate] = useState(today());
  const [customer, setCustomer] = useState('');
  const [newGstin, setNewGstin] = useState('');   // GST number typed for a customer not yet in Tally
  const [listOpen, setListOpen] = useState(false);
  const [group, setGroup] = useState('');
  const [newGroup, setNewGroup] = useState('');
  const [ownNo, setOwnNo] = useState(false);
  const [invoiceNo, setInvoiceNo] = useState('');
  const [creditDays, setCreditDays] = useState('');
  const [lines, setLines] = useState<Line[]>(() => [newLine()]);
  const [kind, setKind] = useState<'intra' | 'inter'>('intra');
  const [included, setIncluded] = useState(false);      // the typed amounts already hold the GST
  const [files, setFiles] = useState<File[]>([]);       // copies of the invoice, uploaded when it is saved
  const uploaded = useRef<{ key: string; ids: string[] } | null>(null);
  const refreshAttachments = useRefreshAttachments();
  const [tried, setTried] = useState(false);
  const [done, setDone] = useState<null | { no: string; customer: string; total: number; vch: string | null; created: string[]; queued: boolean }>(null);
  // a new amount or rate: its GST is worked out again
  const setLine = (id: number, patch: Partial<Line>) => setLines((ls) => ls.map((l) => (l.id === id
    ? { ...l, ...('amount' in patch || 'rate' in patch || 'customRate' in patch ? { gstTyped: null } : {}), ...patch } : l)));
  const forgetTyped = () => setLines((ls) => ls.map((l) => ({ ...l, gstTyped: null })));
  const lastLedger = () => remembered(`tf_invoice_ledger|${company}`) || usualSalesLedger(s?.income_ledgers || []);

  const setup = useQuery<Setup>({
    queryKey: ['invoice-setup', company, date],
    queryFn: async () => (await api.get('/customers/invoice-setup', { params: { company, invoice_date: date } })).data,
    enabled: !!company,
    retry: false,
  });
  const s = setup.data;
  useEffect(() => {
    if (!s) return;
    setLines((ls) => ls.map((l) => (l.ledger ? l : { ...l, ledger: remembered(`tf_invoice_ledger|${company}`) || usualSalesLedger(s.income_ledgers) })));
    if (!group) setGroup(remembered(`tf_invoice_group|${company}`) || 'Sundry Debtors');
  }, [s]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!editMode || loaded) return;
    const co = sp.get('company');
    if (co && co !== company) { setCompany(co); return; }
    if (!company) return;
    let cancelled = false;
    (async () => {
      try {
        let d: any;
        if (editRef) {
          d = (await api.get('/customers/invoices/detail', { params: { company, customer: sp.get('customer') || '', ref: editRef } })).data;
        } else {
          const e = ((await api.get('/pending')).data as any[]).find((x) => x.id === pendingId && x.kind === 'invoice');
          if (!e) throw new Error('This invoice is no longer waiting in Pending.');
          d = { ...e.payload };
        }
        if (cancelled) return;
        setCustomer(d.customer || sp.get('customer') || '');
        setInvoiceNo(d.invoice_no || '');
        setDate(d.invoice_date || today());
        setCreditDays(d.credit_days != null ? String(d.credit_days) : '');
        setKind(d.gst_kind === 'inter' ? 'inter' : 'intra');
        if (d.customer_group) setGroup(d.customer_group);
        const given = (d.lines || []).filter((l: any) => l.gst_amount != null && Number(l.gst_rate) > 0);
        const anyGstIncluded = given.length > 0 && given.every((l: any) =>
          Math.abs(r2((Number(l.amount) + Number(l.gst_amount)) * 100 / (100 + Number(l.gst_rate))) - Number(l.amount)) < 0.005);
        setIncluded(anyGstIncluded);
        setLines((d.lines || []).map((l: any) => {
          const r = Number(l.gst_rate) || 0;
          const preset = [5, 12, 18, 28].includes(r);
          const amt = anyGstIncluded && l.gst_amount != null ? r2(Number(l.amount) + Number(l.gst_amount)) : l.amount;
          return {
            ...newLine(l.ledger),
            group: l.group || 'Sales Accounts',
            description: l.description || '',
            amount: String(amt),
            gstTyped: !anyGstIncluded && l.gst_amount != null ? Number(l.gst_amount) : null,
            rate: r ? (preset ? String(r) : 'custom') : '',
            customRate: r && !preset ? String(r) : '',
          };
        }));
        setLoaded(true);
      } catch (e: any) {
        if (!cancelled) setLoadError(e?.message && !e?.response ? e.message : apiError(e, 'Could not open this invoice.'));
      }
    })();
    return () => { cancelled = true; };
  }, [editMode, loaded, company]); // eslint-disable-line react-hooks/exhaustive-deps

  const existing = s?.customers.find((c) => norm(c) === norm(customer));
  const isNew = !!customer.trim() && !existing;
  const matches = useMemo(() => {
    const q = norm(customer);
    return (s?.customers || []).filter((c) => !q || norm(c).includes(q)).slice(0, 40);
  }, [s, customer]);
  const customerGstin = existing ? gstinOf(s?.gstin, existing) : gstinProblem(newGstin) ? '' : cleanGstin(newGstin);
  const daysDefault = s ? (existing && s.credit_days.suppliers[existing] !== undefined ? s.credit_days.suppliers[existing] : s.credit_days.default) : 30;
  const days = creditDays.trim() === '' ? daysDefault : parseInt(creditDays, 10) || 0;
  const due = (() => {
    const [y, m, d] = date.split('-').map(Number);
    if (!y) return '';
    const x = new Date(y, m - 1, d + days);
    return `${String(x.getDate()).padStart(2, '0')}-${String(x.getMonth() + 1).padStart(2, '0')}-${x.getFullYear()}`;
  })();
  const finalGroup = group === '__new__' ? newGroup.trim() : group;
  const ledgerIsNew = (name: string) => !!name.trim() && !!s && !s.income_ledgers.some((l) => norm(l) === norm(name));
  // A ledger already in Tally keeps its group; only a new one can be put somewhere.
  const groupInTally = (name: string) => Object.entries(s?.ledger_groups || {}).find(([n]) => norm(n) === norm(name))?.[1] || '';
  const incomeGroups = s?.income_groups || INCOME_GROUPS;
  const isNewGroup = (g: string) => !!g.trim() && !incomeGroups.some((x) => norm(x) === norm(g));
  const blockedGroup = (g: string) => !!g.trim() && (s?.all_groups || []).some((x) => norm(x) === norm(g)) && isNewGroup(g);
  const ledgerNames = [...new Set([...(s?.income_ledgers || []), ...INCOME_GROUPS.flatMap((g) => MASTER_LEDGERS[g] || [])])];

  // Same sums as the server: GST per line (half each for CGST / SGST), added up per tax.
  // GST included: the amount before GST and the GST add up to exactly what was typed.
  const figures = lines.map((l) => {
    const typed = r2(parseFloat(l.amount) || 0);
    const rate = lineRate(l);
    const base = included && rate > 0 ? r2(typed * 100 / (100 + rate)) : typed;
    const worked = rate <= 0 ? 0 : included ? r2(typed - base) : kind === 'inter' ? r2(base * rate / 100) : r2(2 * r2(base * rate / 200));
    const own = rate > 0 ? l.gstTyped ?? null : null;          // CGST + SGST / IGST typed as on the invoice
    if (own !== null) {
      const half = r2(own / 2);
      return { base: included ? r2(typed - own) : typed, rate, gst: own, worked, cgst: half, sgst: r2(own - half) };
    }
    const cgst = included ? r2(worked / 2) : r2(base * rate / 200);
    return { base, rate, gst: worked, worked, cgst, sgst: included ? r2(worked - cgst) : cgst };
  });
  const anyGst = figures.some((f) => f.rate > 0);
  const taxable = r2(figures.reduce((a, f) => a + f.base, 0));
  const sum = (pick: (f: (typeof figures)[number]) => number) => r2(figures.reduce((a, f) => a + (f.rate > 0 ? pick(f) : 0), 0));
  const taxes: [string, number][] = !anyGst ? [] : kind === 'inter' ? [['IGST', sum((f) => f.gst)]] : [['CGST', sum((f) => f.cgst)], ['SGST', sum((f) => f.sgst)]];
  const total = r2(taxable + taxes.reduce((a, [, v]) => a + v, 0));

  const problems = useMemo(() => {
    const p: string[] = [];
    if (!customer.trim()) p.push('Enter the customer.');
    if (isNew && !finalGroup && !editMode) p.push('Choose a group for the new customer.');
    if (isNew && !editMode && gstinProblem(newGstin)) p.push(gstinProblem(newGstin));
    if (ownNo && !invoiceNo.trim() && !editMode) p.push('Type the invoice number, or use the automatic one.');
    lines.forEach((l, i) => {
      const n = lines.length > 1 ? ` (line ${i + 1})` : '';
      const newLed = !!l.ledger.trim() && !!s && !s.income_ledgers.some((x) => norm(x) === norm(l.ledger));
      const newGrp = !!l.group.trim() && !(s?.income_groups || INCOME_GROUPS).some((x) => norm(x) === norm(l.group));
      const blockedGrp = !!l.group.trim() && (s?.all_groups || []).some((x) => norm(x) === norm(l.group)) && newGrp;
      if (!l.ledger.trim()) p.push(`Choose the sales / income ledger${n}.`);
      if (newLed && !l.group.trim()) p.push(`Choose the Tally group${n}.`);
      if (newLed && blockedGrp) p.push(`'${l.group.trim()}' is not an income group in Tally${n}.`);
      if (!((parseFloat(l.amount) || 0) > 0)) p.push(`Enter the amount${n}.`);
      if (l.rate === 'custom') {
        const r = parseFloat(l.customRate);
        if (!(r > 0 && r <= 100)) p.push(`Type a GST rate between 0 and 100 %${n}.`);
      }
      if (l.gstTyped != null && figures[i].rate > 0) {
        const wrong = gstDiffers(figures[i].gst, figures[i].worked, `GST${n}`);
        if (wrong) p.push(wrong);
      }
    });
    return p;
  }, [customer, isNew, finalGroup, ownNo, invoiceNo, lines, editMode, s, newGstin, included, kind]);

  const figuresOf = (l: Line) => figures[lines.indexOf(l)];
  const save = useMutation({
    mutationFn: async () => {
      const body = {
        invoice_date: date, gst_kind: kind,
        lines: lines.map((l) => ({ ledger: l.ledger.trim(), group: l.group.trim() || 'Sales Accounts', group_parent: ledgerIsNew(l.ledger) && isNewGroup(l.group) ? 'Sales Accounts' : '', description: l.description.trim(),
          amount: figuresOf(l).base, gst_rate: lineRate(l), ...((included || l.gstTyped != null) && lineRate(l) > 0 ? { gst_amount: figuresOf(l).gst } : {}) })),
        credit_days: creditDays.trim() === '' ? null : days,
      };
      if (editRef) return (await api.put('/customers/invoices', { ...body, company, customer: existing || customer, original_ref: editRef }, { timeout: 180000 })).data;
      if (pendingId) return (await api.put(`/pending/${pendingId}`, body)).data;
      const key = company + '|' + files.map((f) => f.name + f.size).join(',');
      if (files.length && uploaded.current?.key !== key) uploaded.current = { key, ids: await uploadFiles(company, files) };
      return (await api.post('/customers/invoices', {
        ...body, attachment_ids: files.length ? uploaded.current?.ids ?? [] : [], company, customer: existing || customer, customer_group: finalGroup || 'Sundry Debtors', invoice_no: ownNo ? invoiceNo.trim() : '',
        ...(existing || !cleanGstin(newGstin) ? {} : { party_gstin: cleanGstin(newGstin) }),
      }, { timeout: 180000 })).data;   // a big Tally can take long to save
    },
    onSuccess: (r) => {
      if (editMode) {
        success(pendingId ? 'Saved' : 'Invoice changed', pendingId ? 'The invoice will be posted with these details.' : (r.message || 'The invoice was changed in Tally.'));
        qc.invalidateQueries({ queryKey: ['unpaid-invoices'] });
        qc.invalidateQueries({ queryKey: ['customer-statement'] });
        qc.invalidateQueries({ queryKey: ['customer-summary'] });
        qc.invalidateQueries({ queryKey: ['pending'] });
        navigate(pendingId ? '/pending' : `/customers?customer=${encodeURIComponent(customer)}`);
        return;
      }
      remember(`tf_invoice_ledger|${company}`, lines[0].ledger.trim());
      if (isNew && finalGroup) remember(`tf_invoice_group|${company}`, finalGroup);
      setDone({ no: r.invoice_no, customer: r.customer, total: r.total, vch: r.voucher_no ? `${r.vch_type} ${r.voucher_no}` : null,
        created: r.created || [], queued: !!r.queued });
      success(r.queued ? 'Invoice saved in Pending' : 'Invoice saved', r.message);
      qc.invalidateQueries({ queryKey: ['invoice-setup'] });
      qc.invalidateQueries({ queryKey: ['unpaid-invoices'] });
      qc.invalidateQueries({ queryKey: ['masters', company] });
      qc.invalidateQueries({ queryKey: ['pending'] });
      setFiles([]); uploaded.current = null; refreshAttachments(); setIncluded(false); setNewGstin('');
      setCustomer(''); setInvoiceNo(''); setOwnNo(false); setCreditDays(''); setLines([newLine(lines[0].ledger.trim())]); setTried(false); setNewGroup('');
      window.scrollTo({ top: 0, behavior: 'smooth' });
    },
  });
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (!problems.length) save.mutate();
  };

  return (
    <div className="space-y-3">
      <PageHeader compact icon={editMode ? Pencil : FileText} title={editMode ? `Edit Invoice ${invoiceNo}` : 'Add Invoice'}
        subtitle={editMode ? 'The customer and the invoice number stay the same.' : 'A sales invoice to a customer, saved in Tally. New customers are created for you.'}
        actions={<>{!editMode && <Link to="/import?kind=invoice" className="px-3 py-2 text-xs font-bold text-text-muted hover:text-text border border-border rounded-lg">Import from Excel</Link>}
          <select value={company} aria-label="Company" onChange={(e) => { setCompany(e.target.value); setLines([newLine()]); setGroup(''); setCustomer(''); setNewGstin(''); }}
          className="bg-surface border border-border rounded-lg px-3 py-2 text-sm font-bold text-text focus:outline-none focus:border-primary">
          {companies.length === 0 && <option value="">No company open in Tally</option>}
          <CompanyOptions companies={companies} />
        </select>{!editMode && <NewCompanyButton />}</>} />

      {editMode && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border border-primary/30 bg-primary/5 p-4 text-sm" role="status">
          <button type="button" onClick={() => navigate(pendingId ? '/pending' : `/customers?customer=${encodeURIComponent(sp.get('customer') || '')}`)}
            className="inline-flex items-center gap-1.5 text-primary font-semibold hover:underline"><ArrowLeft className="w-4 h-4" /> Back</button>
          <span className="text-text-muted">
            {pendingId ? 'This invoice is waiting in Pending and has not reached Tally yet.' : 'The old invoice is replaced in Tally by this one. If Tally refuses the new one, the old one is put back. GST rates are worked out from the old invoice: check them before saving.'}
          </span>
          {!loaded && !loadError && <span className="text-text-muted">Opening the invoice...</span>}
        </div>
      )}
      {loadError && <div className="text-sm text-error p-4 border border-error/30 rounded-xl bg-error/5" role="alert">{loadError}</div>}

      {s?.offline && !editRef && (
        <div className="flex items-start gap-3 rounded-xl border border-warn/40 bg-warn/10 p-4 text-sm" role="status">
          <WifiOff className="w-5 h-5 text-warn shrink-0" />
          <div><b className="text-text">Tally Prime is offline.</b> <span className="text-text-muted">
            You can still save invoices: they wait in Pending and are posted when Tally is back.
            Customers and ledgers are from the last copy read ({s.as_of}).</span></div>
        </div>
      )}

      {done && (
        <div className={`flex flex-wrap items-center gap-3 rounded-xl border p-4 ${done.queued ? 'border-warn/40 bg-warn/10' : 'border-success/40 bg-success/10'}`} role="status">
          {done.queued ? <Clock className="w-5 h-5 text-warn shrink-0" /> : <CheckCircle2 className="w-5 h-5 text-success shrink-0" />}
          <div className="flex-1 min-w-[240px] text-sm">
            <div className="font-bold text-text">
              {done.queued ? `Invoice ${done.no} for ${formatINR(done.total)} (${done.customer}) is saved and waiting for Tally.`
                : `Invoice ${done.no} for ${formatINR(done.total)} saved to ${done.customer}.`}
            </div>
            <div className="text-text-muted mt-0.5">
              {done.queued ? <>It is in <button type="button" onClick={() => navigate('/pending')} className="text-primary font-semibold hover:underline">Pending</button> and will be posted when Tally Prime is back.</>
                : <>Tally Vch No.: <b className="font-mono text-text">{done.vch || 'not read yet'}</b>
                  {done.created.length > 0 && <> · Created in Tally: {done.created.join(', ')}</>}</>}
            </div>
          </div>
          {hasPermission('receive_payment') && (
            <button type="button" onClick={() => navigate(`/receive-payment?company=${encodeURIComponent(company)}&customer=${encodeURIComponent(done.customer)}&invoice=${encodeURIComponent(done.no)}`)}
              className="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-sm font-bold">Receive payment now</button>
          )}
          <button type="button" onClick={() => setDone(null)} aria-label="Close" className="text-text-muted hover:text-text"><X className="w-4 h-4" /></button>
        </div>
      )}

      {setup.isError && (
        <div className="text-sm text-error p-4 border border-error/30 rounded-xl bg-error/5">
          {(setup.error as any)?.response?.data?.detail || 'Could not read the company from Tally Prime.'}
        </div>
      )}

      <form className="grid grid-cols-1 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] gap-4 w-full items-start" onSubmit={submit} noValidate>
        {/* Left: the invoice, in one box (like Add a Bill) */}
        <div className="bg-surface border border-border rounded-xl shadow-xs p-4 space-y-4 min-w-0">
          <div>
            <span className={lbl}>Customer <span className="text-error">*</span></span>
            <div className="relative">
              <Search className="w-4 h-4 text-text-muted absolute left-3 top-3.5" />
              <input value={customer} aria-label="Customer" autoComplete="off" disabled={editMode} placeholder="Search a customer, or type a new name"
                onChange={(e) => { setCustomer(e.target.value); setListOpen(true); }} onFocus={() => setListOpen(true)}
                onBlur={() => setTimeout(() => setListOpen(false), 150)} className={`${input} pl-9`} />
              {listOpen && !editMode && (matches.length > 0 || isNew) && (
                <ul className="absolute z-10 mt-1 w-full max-h-64 overflow-y-auto rounded-lg border border-border bg-surface shadow-xl divide-y divide-border" role="listbox">
                  {isNew && (
                    <li role="option" aria-selected="false">
                      <button type="button" onMouseDown={(e) => e.preventDefault()} onClick={() => setListOpen(false)}
                        className="w-full flex items-center gap-2 px-4 py-2.5 text-left text-sm text-primary font-semibold hover:bg-primary/10">
                        <Plus className="w-4 h-4" /> New customer "{customer.trim()}"
                      </button>
                    </li>
                  )}
                  {matches.map((c) => (
                    <li key={c} role="option" aria-selected={c === existing}>
                      <button type="button" onMouseDown={(e) => e.preventDefault()} onClick={() => { setCustomer(c); setListOpen(false); }}
                        className="w-full px-4 py-2.5 text-left text-sm text-text hover:bg-surface-raised">{c}</button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            {existing && <p className="text-xs text-success mt-2">Existing customer in Tally.</p>}
            {s && !(editMode && !existing) && <PartyGstin company={company} party={existing || customer.trim()} exists={!!existing} saved={existing ? customerGstin : ''}
              value={newGstin} onChange={setNewGstin} onSaved={() => { qc.invalidateQueries({ queryKey: ['invoice-setup'] }); qc.invalidateQueries({ queryKey: ['masters', company] }); }} />}
            {isNew && !editMode && (
              <div className="mt-3 rounded-lg border border-primary/30 bg-primary/5 p-3 space-y-2">
                <div className="text-sm text-text"><b>New customer:</b> "{customer.trim()}" will be created in Tally (bill-wise on).</div>
                <label className={lbl} htmlFor="inv-group">Put in group</label>
                <div className="flex flex-wrap gap-2">
                  <select id="inv-group" value={group} onChange={(e) => setGroup(e.target.value)} className={`${input} max-w-xs`}>
                    {(s?.customer_groups || ['Sundry Debtors']).map((g) => <option key={g} value={g}>{g}</option>)}
                    <option value="__new__">+ New group...</option>
                  </select>
                  {group === '__new__' && (
                    <input value={newGroup} onChange={(e) => setNewGroup(e.target.value)} placeholder="e.g. Students 2026" aria-label="New group name"
                      className={`${input} max-w-xs`} />
                  )}
                </div>
                {group === '__new__' && <p className="text-xs text-text-muted">The group is created inside Sundry Debtors.</p>}
              </div>
            )}
          </div>

          <div>
            <div className="grid gap-4 sm:grid-cols-3">
              <div className="sm:col-span-1">
                <span className={lbl}>Invoice number</span>
                {editMode ? (
                  <div className={`${input} font-mono bg-surface-raised`} aria-label="Invoice number (stays the same)">{invoiceNo || '...'}</div>
                ) : ownNo ? (
                  <input aria-label="Invoice number" value={invoiceNo} onChange={(e) => setInvoiceNo(e.target.value)} className={`${input} font-mono`} placeholder="Your number" />
                ) : (
                  <div className={`${input} font-mono bg-surface-raised`} aria-label="Automatic invoice number">{s?.next_invoice_no || '...'}</div>
                )}
                {!editMode && (
                  <button type="button" onClick={() => { setOwnNo(!ownNo); setInvoiceNo(''); }} className="text-xs text-primary font-semibold mt-1 hover:underline">
                    {ownNo ? 'Use the automatic number' : 'Type my own number'}
                  </button>
                )}
              </div>
              <div>
                <label className={lbl} htmlFor="inv-date">Invoice date</label>
                <input id="inv-date" type="date" value={date} onChange={(e) => setDate(e.target.value)} className={input} />
              </div>
              <div>
                <label className={lbl} htmlFor="inv-days">Credit days</label>
                <input id="inv-days" type="number" min="0" max="365" value={creditDays} placeholder={String(daysDefault)}
                  onChange={(e) => setCreditDays(e.target.value.replace(/[^0-9]/g, '').slice(0, 3))} className={`${input} font-mono`} />
                <p className="text-xs text-text-muted mt-1">Due {due}</p>
              </div>
            </div>
          </div>

          <div className="border-t border-border pt-3 space-y-3">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <div className="flex items-center gap-2">
                <span className="text-2xs uppercase tracking-wider text-text-muted font-bold">GST is</span>
                <div className={segBox} role="radiogroup" aria-label="GST is">
                  {([[false, 'Extra', 'GST is extra'], [true, 'Included', 'GST is included']] as [boolean, string, string][]).map(([v, text, full]) => (
                    <button key={text} type="button" role="radio" aria-label={full} aria-checked={included === v} onClick={() => { forgetTyped(); setIncluded(v); }} className={seg(included === v)}>{text}</button>))}
                </div>
              </div>
              <div className={segBox} role="radiogroup" aria-label="Customer state">
                {([['intra', 'Same state: CGST + SGST'], ['inter', 'Other state: IGST']] as const).map(([k, t]) => (
                  <button key={k} type="button" role="radio" aria-checked={kind === k} onClick={() => { forgetTyped(); setKind(k); }} className={seg(kind === k)}>{t}</button>))}
              </div>
            </div>
            <div>
            <div className="divide-y divide-border rounded-lg border border-border px-3">
              {lines.map((l, i) => {
                const lb = i === 0 ? lbl : 'sr-only';
                return (
                  <div key={l.id} className="py-3" data-testid="invoice-line">
                    <div className="grid gap-3 items-start sm:grid-cols-2 mb-3">
                      <div>
                        <label className={lb} htmlFor={`inv-ledger-${l.id}`}>Sales / income ledger</label>
                        <TypeOrPick id={`inv-ledger-${l.id}`} value={l.ledger} options={ledgerNames} className={input} placeholder="Pick or type a name"
                          onChange={(v) => { const g = groupInTally(v) || masterGroupOf(v); setLine(l.id, { ledger: v, ...(INCOME_GROUPS.includes(g) || incomeGroups.some((x) => norm(x) === norm(g)) ? { group: g } : {}) }); }} />
                        {ledgerIsNew(l.ledger) && !blockedGroup(l.group) && <p className="text-xs text-primary mt-1">New ledger: created under {l.group}.</p>}
                      </div>
                      <div>
                        <label className={lb} htmlFor={`inv-lgroup-${l.id}`}>Tally group <span className="text-error">*</span></label>
                        <TypeOrPick id={`inv-lgroup-${l.id}`} options={incomeGroups} className={input} placeholder="Pick or type a group"
                          value={groupInTally(l.ledger) || l.group}
                          onChange={(v) => setLine(l.id, groupInTally(l.ledger) ? { group: v, ledger: '' } : { group: v })} />
                        {ledgerIsNew(l.ledger) && blockedGroup(l.group) && (
                          <p className="text-xs text-error mt-1">'{l.group.trim()}' exists in Tally as a non-income group. Pick an income group.</p>
                        )}
                        {ledgerIsNew(l.ledger) && isNewGroup(l.group) && !blockedGroup(l.group) && <p className="text-xs text-text-muted mt-1">New group: made inside Sales Accounts.</p>}
                      </div>
                    </div>
                    <div className={`grid gap-3 items-start ${lines.length > 1 ? 'sm:grid-cols-[1.6fr_1fr_1fr_auto]' : 'sm:grid-cols-[1.6fr_1fr_1fr]'}`}>
                      <div>
                        <label className={lb} htmlFor={`inv-desc-${l.id}`}>Description (optional)</label>
                        <input id={`inv-desc-${l.id}`} value={l.description} onChange={(e) => setLine(l.id, { description: e.target.value })} className={input} placeholder="e.g. Course fee, November" />
                      </div>
                      <div>
                        <label className={lb} htmlFor={`inv-amount-${l.id}`}>{figures[i].rate <= 0 ? 'Amount (₹)' : included ? 'Amount with GST' : 'Amount before GST'}</label>
                        <input id={`inv-amount-${l.id}`} type="number" min="0.01" step="0.01" value={l.amount} onChange={(e) => setLine(l.id, { amount: e.target.value })}
                          className={`${input} font-mono font-bold text-right`} placeholder="0.00" />
                      </div>
                      <div>
                        <label className={lb} htmlFor={`inv-gst-${l.id}`}>GST</label>
                        <select id={`inv-gst-${l.id}`} value={l.rate} onChange={(e) => setLine(l.id, { rate: e.target.value })} className={input}>
                          <option value="">No GST</option>
                          {(s?.gst_rates || [5, 12, 18, 28]).map((r) => <option key={r} value={String(r)}>{r}%</option>)}
                          <option value="custom">Other %...</option>
                        </select>
                        {l.rate === 'custom' && (
                          <input aria-label={`Custom GST rate line ${i + 1}`} type="number" min="0.01" max="100" step="0.01" value={l.customRate}
                            onChange={(e) => setLine(l.id, { customRate: e.target.value })} placeholder="e.g. 3 or 0.25" className={`${input} font-mono mt-2`} />
                        )}
                      </div>
                      {lines.length > 1 && (
                        <div className={i === 0 ? 'sm:pt-5' : ''}>
                          <button type="button" onClick={() => setLines((ls) => ls.filter((x) => x.id !== l.id))} aria-label={`Remove line ${i + 1}`}
                            className="p-2 text-text-muted hover:text-error"><Trash2 className="w-4 h-4" /></button>
                        </div>
                      )}
                    </div>
                    {figures[i].rate > 0 && (parseFloat(l.amount) || 0) > 0 && (
                      <div className="mt-2 max-w-xs"><GstBoxes key={kind} label={lines.length > 1 ? `Line ${i + 1}` : ''} kind={kind} gst={figures[i].gst} onType={(g) => setLine(l.id, { gstTyped: g })} /></div>
                    )}
                    {figures[i].gst > 0 && <p className="text-xs text-text-muted mt-1.5">GST {figures[i].rate}%: {formatINR(figures[i].gst)} · {included ? `Before GST ${formatINR(figures[i].base)}` : `Line total ${formatINR(r2(figures[i].base + figures[i].gst))}`}</p>}
                  </div>
                );
              })}
            </div>
            {lines.length < MAX_LINES && (
              <button type="button" onClick={() => setLines((ls) => [...ls, newLine(ls[ls.length - 1]?.ledger || lastLedger())])}
                className="mt-3 inline-flex items-center gap-1.5 text-sm font-semibold text-primary hover:underline">
                <Plus className="w-4 h-4" /> Add another line
              </button>
            )}
            </div>
          </div>

          {!editMode && (
            <AttachmentPicker label="Invoice copy" hint="Optional: JPG, PNG or PDF, up to 10 MB each." files={files} onChange={setFiles} disabled={save.isPending} />
          )}

          <div className="border-t border-border pt-3 flex flex-col gap-3">
          {tried && problems.length > 0 && (
            <ul className="mt-3 text-xs text-error space-y-1" role="alert">{problems.map((p) => <li key={p}>• {p}</li>)}</ul>
          )}
          <button type="submit" disabled={save.isPending || !s || !loaded}
            className="w-full sm:w-auto sm:self-end px-7 py-3 rounded-lg bg-primary hover:bg-primary-hover text-white text-sm font-bold disabled:opacity-60 transition">
            {save.isPending ? 'Saving...' : editMode ? `Save changes${total > 0 ? ` (${formatINR(total)})` : ''}` : `${s?.offline ? 'Save to Pending' : 'Save invoice'}${total > 0 ? ` of ${formatINR(total)}` : ''}`}
          </button>
          </div>
        </div>

        {/* Right: what goes into Tally */}
        <aside className="bg-surface border border-border rounded-xl p-3.5 shadow-xs space-y-2.5 min-w-0">
          <div className="flex items-center gap-2 pb-2 border-b border-border">
            <FileText className="w-3.5 h-3.5 text-success" />
            <h3 className="font-bold text-2xs uppercase tracking-wider text-text">Sales Voucher Preview</h3>
          </div>
          <dl className="text-xs space-y-2">
            <div className="flex justify-between gap-3"><dt className="text-text-muted">Company</dt><dd className="font-bold">{company}</dd></div>
            <div className="flex justify-between gap-3"><dt className="text-text-muted">Customer</dt>
              <dd className="font-semibold text-right truncate">{customer.trim() || '-'}{isNew && <span className="ml-1 text-2xs text-primary font-bold">NEW</span>}</dd></div>
            {customer.trim() && (
              <div className="flex justify-between gap-3" data-testid="preview-gstin"><dt className="text-text-muted">Customer GST number</dt>
                <dd className={customerGstin ? 'font-mono font-bold' : 'text-text-muted'}>{customerGstin || 'Not added'}</dd></div>
            )}
            <div className="flex justify-between gap-3"><dt className="text-text-muted">Invoice</dt><dd className="font-mono">{editMode || ownNo ? invoiceNo || '-' : s?.next_invoice_no || '-'}</dd></div>
            <div className="flex justify-between gap-3"><dt className="text-text-muted">Due</dt><dd>{due}</dd></div>
            <div className="flex justify-between border-t border-border pt-2"><dt className="text-text-muted">Amount{anyGst ? ' before GST' : ''}</dt><dd className="font-mono">{formatINR(taxable)}</dd></div>
            {taxes.map(([n, v]) => (
              <div key={n} className="flex justify-between"><dt className="text-text-muted">{n}</dt><dd className="font-mono">{formatINR(v)}</dd></div>
            ))}
            <div className="flex justify-between items-baseline font-bold"><dt>Total</dt><dd className="font-mono text-base text-success" data-testid="invoice-total">{formatINR(total)}</dd></div>
          </dl>
          <div className="mt-3 border-t border-border pt-3" data-testid="invoice-entries">
            <div className="text-2xs font-bold uppercase tracking-wider text-text-muted mb-2">Entries made in Tally</div>
            <ul className="space-y-2 text-xs">
              {([
                ['Dr', customer.trim() || 'Customer', existing ? groupFor(s?.group_of_customer, existing, 'Sundry Debtors') : finalGroup || 'Sundry Debtors', total],
                ...lines.map((l, i) => ['Cr', l.ledger.trim() || 'Sales ledger', groupInTally(l.ledger) || l.group.trim(), figures[i].base]),
                ...taxes.map(([n, v]) => ['Cr', n, 'Duties & Taxes', v]),
              ] as [string, string, string, number][]).map(([side, who, under, value], i) => (
                <li key={i} className="flex justify-between items-start gap-2">
                  <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                    <span className={`text-3xs font-bold px-1 rounded ${side === 'Dr' ? 'text-primary bg-primary/10' : 'text-success bg-success/10'}`}>{side}</span>
                    <span className="text-text break-words">{who}</span>
                    <GroupTag group={under} />
                  </div>
                  <span className="font-mono font-bold text-text whitespace-nowrap">{formatINR(value)}</span>
                </li>))}
            </ul>
          </div>
        </aside>
      </form>
    </div>
  );
};

