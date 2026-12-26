import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import { AlertTriangle, CheckCircle2, Download, Edit2, FileSpreadsheet, RotateCcw, Upload, X } from 'lucide-react';
import { api } from '../services/api';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import { useCompanies } from '../components/Common/useCompanies';
import { CompanyOptions } from '../components/Common/CompanyOptions';
import { PageHeader } from '../components/Common/PageHeader';
import { StatCard } from '../components/Common/StatCard';
import { ConfirmDeleteModal } from '../components/Customers/ConfirmDeleteModal';
import { downloadError, downloadFile } from '../utils/download';
import { apiError } from '../utils/customerChanges';
import { formatINR } from '../utils/formatters';
import { usualRate } from '../utils/gst';
import { ImportGstCells } from '../components/Gst/ImportGstCells';

type Kind = 'bill' | 'invoice' | 'payment' | 'receipt';
const KINDS: Kind[] = ['bill', 'invoice', 'payment', 'receipt'];
type Label = 'ready' | 'check' | 'new' | 'problem';
export interface ImportLine { row?: number; amount: number | null; gst_rate: number; gst_amount?: number | null; gst_error?: string; gst_file?: Record<string, number | null>; item?: string; group?: string; ledger?: string; description?: string }
export interface ImportDocData {
  date: string | null; party: string; ref: string; gst_kind: 'intra' | 'inter' | null; credit_days: number | null; lines: ImportLine[];
  tds?: { mode: string | null; section: string; rate: number | null; reason: string }; customer_group?: string; gstin?: string;
  // payments and receipts (one row each)
  amount?: number | null; mode?: string; bank_account?: string; instrument_ref?: string; instrument_date?: string | null;
  tds_amount?: number | null; writeoff_amount?: number | null; roundoff_amount?: number | null;
}
export interface ImportDocRow {
  id: number; seq: number; rows: number[]; data: ImportDocData; label: Label; messages: { level: string; text: string }[];
  include: boolean; accept_new: boolean; status: 'waiting' | 'posted' | 'pending' | 'failed' | 'skipped' | 'undone'; postable: boolean;
  result: { preview?: { base: number; gst: number; total: number; tds?: number; tds_text?: string; party?: string; gstin?: string }; voucher_no?: string | null; ref?: string; message?: string; undo_error?: string };
}
export interface ImportBatch {
  id: string; company: string; kind: Kind; file_name: string; status: 'checked' | 'posting' | 'done' | 'undone'; docs: ImportDocRow[];
  counts: Record<string, number>; totals: { to_post: Record<string, number>; all: Record<string, number> };
  undo?: { deleted: number; kept: string[]; names_left?: string[]; note?: string };
  new_names?: NewName[]; party_groups?: string[]; tally_edu?: boolean;
}
export interface NewName {
  key: string; kind: 'party' | 'ledger'; name: string; similar: string[]; lookalike: string; docs: number;
  create?: boolean; group?: string; pan?: string | null; confirm_similar?: boolean; twins?: string[];
}

const WORD = { bill: 'bill', invoice: 'invoice', payment: 'payment', receipt: 'receipt' } as const;
const TITLE = { bill: 'Bill', invoice: 'Invoice', payment: 'Payment', receipt: 'Receipt' } as const;
const TAB = { bill: 'Supplier bills', invoice: 'Sales invoices', payment: 'Payments', receipt: 'Receipts' } as const;
const PERMISSION = { bill: 'add_bill', invoice: 'add_invoice', payment: 'pay_bill', receipt: 'receive_payment' } as const;
const isMoney = (k: Kind) => k === 'payment' || k === 'receipt';
const isSupplier = (k: Kind) => k === 'bill' || k === 'payment';
const NUMBER = { bill: 'Bill no', invoice: 'Invoice no', payment: 'Bill no', receipt: 'Invoice no' } as const;
const perKind = <T,>(value: T): Record<Kind, T> => ({ bill: value, invoice: value, payment: value, receipt: value });
const LABEL: Record<Label, { text: string; cls: string }> = {
  ready: { text: 'Ready', cls: 'bg-success/10 text-success border-success/40' },
  check: { text: 'Check', cls: 'bg-warn/10 text-warn border-warn/40' },
  new: { text: 'New', cls: 'bg-info/10 text-info border-info/40' },
  problem: { text: 'Problem', cls: 'bg-error/10 text-error border-error/40' },
};
const STATUS: Record<string, string> = { posted: 'Posted', pending: 'In Pending', failed: 'Not posted', undone: 'Undone', skipped: 'Skipped' };
/** The import left open on each tab is remembered for this browser session (page refresh, other pages and back). */
const openKey = (company: string, kind: Kind) => `tf_import_open|${company}|${kind}`;
const remember = (company: string, kind: Kind, id: string | null) => {
  try { if (id) sessionStorage.setItem(openKey(company, kind), id); else sessionStorage.removeItem(openKey(company, kind)); } catch { /* private mode: not remembered */ }
};
const remembered = (company: string, kind: Kind) => { try { return sessionStorage.getItem(openKey(company, kind)); } catch { return null; } };

const dmy = (s?: string | null) => (s && s.length === 10 ? `${s.slice(8, 10)}-${s.slice(5, 7)}-${s.slice(0, 4)}` : s || '');

/** Import bills, invoices, payments or receipts from TallyFlow's Excel template: check, fix, post in date order, result, undo. */
export const ImportPage: React.FC = () => {
  const { hasPermission } = useAuth();
  const { success, error } = useToast();
  const qc = useQueryClient();
  const { companies, company, setCompany } = useCompanies();
  const [sp, setSp] = useSearchParams();
  const allowed = KINDS.filter((k) => hasPermission(PERMISSION[k]));
  const kind: Kind = allowed.find((k) => k === sp.get('kind')) || allowed[0] || 'bill';
  // Each tab keeps its own open import and chosen file: switching Bills <-> Invoices loses nothing
  const [batches, setBatches] = useState<Record<Kind, ImportBatch | null>>(perKind<ImportBatch | null>(null));
  const [files, setFiles] = useState<Record<Kind, File | null>>(perKind<File | null>(null));
  const batch = batches[kind];
  const file = files[kind];
  const setBatchOf = (b: ImportBatch) => { setBatches((x) => ({ ...x, [b.kind]: b })); remember(b.company, b.kind, b.id); };
  const closeBatch = () => { setBatches((x) => ({ ...x, [kind]: null })); setFiles((x) => ({ ...x, [kind]: null })); remember(company, kind, null); };
  const setFile = (f: File | null) => setFiles((x) => ({ ...x, [kind]: f }));
  const [busy, setBusy] = useState<'' | 'check' | 'post' | 'undo' | 'template'>('');
  const [filter, setFilter] = useState<'all' | Label | 'done'>('all');
  const [editing, setEditing] = useState<ImportDocRow | null>(null);
  const [askUndo, setAskUndo] = useState(false);
  const [problem, setProblem] = useState('');
  const stop = useRef(false);
  const word = WORD[kind];

  const recent = useQuery<{ imports: { id: string; file_name: string; status: string; created_at: string; docs: number; posted: number; waiting: number }[] }>({
    queryKey: ['imports', kind, company],
    queryFn: async () => (await api.get('/imports', { params: { kind, company } })).data,
    enabled: !!company,
  });

  const pickKind = (k: Kind) => { setProblem(''); setFilter('all'); setSp(k === 'bill' ? {} : { kind: k }); };
  // reopen the import that was open on this tab (after a refresh or coming back to the page)
  useEffect(() => {
    if (!company || batches[kind]) return;
    const id = remembered(company, kind);
    if (!id) return;
    api.get<ImportBatch>(`/imports/${id}`)
      .then((r) => { if (r.data.company === company && r.data.kind === kind) setBatches((x) => (x[kind] ? x : { ...x, [kind]: r.data })); })
      .catch(() => remember(company, kind, null));
  }, [company, kind, batches]);
  const template = async () => {
    setBusy('template');
    try { await downloadFile('/imports/template', { kind, company: company || undefined }, `TallyFlow_${TITLE[kind]}_Import_Template.xlsx`); }
    catch (e) { error('Download failed', await downloadError(e, 'Could not make the template.')); }
    finally { setBusy(''); }
  };
  const check = async () => {
    if (!file || !company) return;
    setBusy('check'); setProblem('');
    try {
      const form = new FormData();
      form.append('kind', kind); form.append('company', company); form.append('file', file);
      const res = await api.post<ImportBatch>('/imports', form, { timeout: 300000, headers: { 'Content-Type': 'multipart/form-data' } });
      setBatchOf(res.data); setFilter('all');
      qc.invalidateQueries({ queryKey: ['imports'] });
    } catch (e) { setProblem(apiError(e, 'The file could not be checked.')); }
    finally { setBusy(''); }
  };
  const open = async (id: string) => { setProblem(''); setBatchOf((await api.get<ImportBatch>(`/imports/${id}`)).data); };
  const decide = async (body: Record<string, unknown>) => {
    if (!batch) return;
    try { setBatchOf((await api.put<ImportBatch>(`/imports/${batch.id}/names`, body)).data); }
    catch (e) { error('Not saved', apiError(e, 'Try again.')); }
  };
  const createAll = async (group: string) => {
    if (!batch) return;
    try {
      const r = (await api.put<ImportBatch & { created_names: number }>(`/imports/${batch.id}/names/all`, { group })).data;
      setBatchOf(r);
      success(`${r.created_names} new name${r.created_names === 1 ? '' : 's'} will be created in Tally`, `They are created when the ${WORD[batch.kind]}s are posted.`);
    } catch (e) { error('Not saved', apiError(e, 'Try again.')); }
  };
  const change = async (doc: ImportDocRow, body: Record<string, unknown>) => {
    if (!batch) return;
    try { setBatchOf((await api.patch<ImportBatch>(`/imports/${batch.id}/docs/${doc.id}`, body)).data); setEditing(null); }
    catch (e) { error('Not saved', apiError(e, 'Try again.')); }
  };
  const post = async (retry = false) => {
    if (!batch) return;
    setBusy('post'); stop.current = false;
    let b = batch;
    try {
      let first = true;
      do {
        b = (await api.post<ImportBatch>(`/imports/${b.id}/post`, null, { params: { limit: 3, retry_failed: retry && first }, timeout: 600000 })).data;
        first = false;
        setBatchOf(b);
      } while (b.status === 'posting' && !stop.current);
      if (b.status === 'done') {
        const msg = `${b.counts.posted} ${WORD[b.kind]}(s) posted to Tally${b.counts.pending ? `, ${b.counts.pending} saved in Pending` : ''}${b.counts.failed ? `, ${b.counts.failed} not posted` : ''}.`;
        if (b.counts.failed) error('Import finished: some not posted', msg); else success('Import finished', msg);
      }
    } catch (e) { error('Posting stopped', `${apiError(e, 'Tally did not answer.')} Click Continue to post the rest; nothing is posted twice.`); }
    finally {
      setBusy('');
      qc.invalidateQueries({ queryKey: ['imports'] });
      qc.invalidateQueries({ queryKey: ['unpaid_bills'] });
      qc.invalidateQueries({ queryKey: ['unpaid-invoices'] });
    }
  };
  const undo = async (reason: string) => {
    if (!batch) return;
    setBusy('undo');
    try {
      const b = (await api.delete<ImportBatch>(`/imports/${batch.id}`, { data: { reason } })).data;
      setBatchOf(b); setAskUndo(false);
      success('Import undone', `${b.undo?.deleted ?? 0} deleted from Tally.${b.undo?.kept.length ? ` ${b.undo.kept.length} could not be deleted (see the list).` : ''}${b.undo?.note ? ` ${b.undo.note}` : ''}`);
      qc.invalidateQueries({ queryKey: ['imports'] });
      qc.invalidateQueries({ queryKey: ['unpaid_bills'] });
    } catch (e) { error('Undo failed', apiError(e, 'Try again.')); }
    finally { setBusy(''); }
  };

  const docs = useMemo(() => batch?.docs || [], [batch]);
  const shown = useMemo(() => docs.filter((d) => filter === 'all' || (filter === 'done' ? d.status !== 'waiting' : d.label === filter && ['waiting', 'failed'].includes(d.status))), [docs, filter]);
  const c = batch?.counts || {};
  const done = (c.posted || 0) + (c.pending || 0) + (c.failed || 0);
  const toPost = c.to_post || 0;
  const toRetry = c.to_retry || 0;
  const progressOf = (c.posted || 0) + (c.pending || 0) + (c.failed || 0) + toPost;
  const posted = (c.posted || 0) + (c.pending || 0);
  const canUndo = !!batch && batch.status !== 'undone' && posted > 0;

  return (
    <div className="space-y-4">
      {askUndo && batch && (
        <ConfirmDeleteModal title="Undo this import?" confirmLabel={busy === 'undo' ? 'Deleting...' : `Yes, delete ${posted} from Tally`} busy={busy === 'undo'}
          onClose={() => setAskUndo(false)} onConfirm={undo}>
          Every {word} this file posted ({posted}) is deleted from Tally, each by its own Tally id{isMoney(kind) ? `, and the ${kind === 'payment' ? 'bills' : 'invoices'} they paid are open again.` : ', and their TDS / GST records are cancelled.'}
          {!isMoney(kind) && ` A ${word} that has a ${kind === 'bill' ? 'payment' : 'receipt'} against it is not deleted: it is listed afterwards.`}
        </ConfirmDeleteModal>
      )}
      {editing && batch && <EditDocModal kind={kind} company={batch.company} doc={editing} onClose={() => setEditing(null)} onSave={(data) => change(editing, { data })} />}

      <PageHeader compact icon={FileSpreadsheet} title="Import from Excel"
        subtitle={`Many ${word}s at once from TallyFlow's template. Every ${word} is checked before anything goes to Tally.`}
        actions={<><select value={company} aria-label="Company" onChange={(e) => { setCompany(e.target.value); setBatches(perKind<ImportBatch | null>(null)); setFiles(perKind<File | null>(null)); }}
          className="bg-surface border border-border rounded-lg px-3 py-2 text-sm font-bold text-text focus:outline-none focus:border-primary">
          {companies.length === 0 && <option value="">No company open in Tally</option>}
          <CompanyOptions companies={companies} />
        </select></>} />

      {allowed.length > 1 && (
        <div className="flex gap-1.5" role="tablist" aria-label="What to import">
          {allowed.map((k) => (
            <button key={k} type="button" role="tab" aria-selected={kind === k} onClick={() => pickKind(k)}
              className={`px-4 py-2 rounded-lg text-xs font-bold border ${kind === k ? 'bg-primary/10 text-primary border-primary/40' : 'border-border text-text-muted hover:text-text hover:bg-surface-raised'}`}>
              {TAB[k]}</button>))}
        </div>
      )}

      {!batch && (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <section className="rounded-xl border border-border bg-surface p-5 space-y-4" aria-label="Upload">
            <ol className="space-y-3 text-sm text-text">
              <li><b>1. Download the template</b> for {company || 'the company'} and fill one row {isMoney(kind) ? `for each ${word}` : `per line of a ${word}`}.
                <button type="button" onClick={template} disabled={busy === 'template'}
                  className="ml-2 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-border font-semibold hover:bg-surface-raised disabled:opacity-50">
                  <Download className="w-4 h-4" /> {busy === 'template' ? 'Making...' : `${TITLE[kind]} template`}</button></li>
              <li><b>2. Choose the filled file.</b> Nothing goes to Tally yet.
                <input key={kind} type="file" accept=".xlsx" aria-label="Excel file" onChange={(e) => setFile(e.target.files?.[0] || null)}
                  className="mt-2 block w-full text-sm file:mr-3 file:px-3 file:py-1.5 file:rounded-lg file:border file:border-border file:bg-surface-raised file:font-semibold" /></li>
              {file && <li className="text-xs text-text-muted" data-testid="chosen-file">Chosen: <b className="text-text">{file.name}</b></li>}
              <li><b>3. Check it.</b> Every {word} is shown as Ready, Check, New or Problem.</li>
            </ol>
            <button type="button" onClick={check} disabled={!file || !company || busy === 'check'}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-lg bg-primary hover:bg-primary-hover text-white text-sm font-bold disabled:opacity-50">
              <Upload className="w-4 h-4" /> {busy === 'check' ? 'Checking against Tally...' : 'Check the file'}</button>
            {problem && <div className="rounded-lg border border-error/40 bg-error/5 p-3 text-sm text-error" role="alert">{problem}</div>}
          </section>
          <section className="rounded-xl border border-border bg-surface p-5 text-sm" aria-label="Earlier imports">
            <h3 className="font-bold text-text mb-2">Earlier imports</h3>
            {(recent.data?.imports || []).length === 0 && <p className="text-text-muted">None yet for {company}.</p>}
            <ul className="space-y-2">
              {(recent.data?.imports || []).map((r) => (
                <li key={r.id} className="flex items-center justify-between gap-2">
                  <span className="min-w-0"><span className="font-semibold text-text truncate block">{r.file_name || r.id}</span>
                    <span className="text-xs text-text-muted">{r.created_at?.slice(0, 16).replace('T', ' ')} · {r.posted} of {r.docs} posted{r.status === 'undone' ? ' · undone' : ''}</span></span>
                  <button type="button" onClick={() => open(r.id)} className="shrink-0 px-3 py-1.5 rounded-lg border border-border text-xs font-bold hover:bg-surface-raised">
                    {r.waiting > 0 && r.status !== 'undone' ? 'Continue' : 'Open'}</button>
                </li>))}
            </ul>
          </section>
        </div>
      )}

      {batch && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <div className="text-text-muted"><b className="text-text">{batch.file_name}</b> · {batch.company} · {c.total} {word}s from {c.lines} rows</div>
            <button type="button" onClick={closeBatch} className="inline-flex items-center gap-1 text-xs font-bold text-text-muted hover:text-text">
              <X className="w-3.5 h-3.5" /> Close</button>
          </div>
          {batch.tally_edu && batch.status !== 'undone' && (
            <div className="flex items-start gap-2 rounded-xl border border-warn/40 bg-warn/10 p-3 text-sm" role="alert" data-testid="tally-edu">
              <AlertTriangle className="w-4 h-4 text-warn mt-0.5 shrink-0" />
              <span><b>Tally is in Educational mode.</b> It accepts only the 1st, 2nd and 31st of a month as a date, so {word}s dated on other days are not posted.
                Use a licensed Tally Prime, or change those dates with Edit. With a licensed Tally, click "Try the failed ones again".</span></div>)}
          <div className="grid grid-cols-2 xl:grid-cols-4 gap-3">
            <StatCard label="Ready" value={c.ready || 0} tone="success" sub="Will be posted" />
            <StatCard label="Check" value={c.check || 0} tone="warn" sub="Will be posted; look first" />
            <StatCard label={kind === 'invoice' ? 'New names' : 'New'} value={c.new || 0} tone="info" sub="Posted only if you allow" />
            <StatCard label="Problem" value={c.problem || 0} tone={c.problem ? 'error' : 'success'} sub="Never posted until fixed" />
          </div>

          <section className="rounded-xl border border-border bg-surface p-4 flex flex-wrap items-center gap-3 text-sm" aria-label="Post">
            {batch.status === 'undone' ? <span className="font-semibold text-text-muted">This import was undone.</span> : (
              <>
                <div className="min-w-0 flex-1">
                  <div className="font-semibold text-text" data-testid="to-post">
                    {toPost > 0 ? `${toPost} ${word}(s) to post: ${formatINR(batch.totals.to_post.total)}` + (kind === 'bill' && batch.totals.to_post.tds ? ` (TDS ${formatINR(batch.totals.to_post.tds)})` : '')
                      : toRetry > 0 ? `${toRetry} ${word}(s) not posted${posted ? ` (${posted} posted)` : ''}: fix them with Edit (a fixed one is posted with the next Post), or try them again.`
                      : posted > 0 ? `${posted} ${word}(s) posted.` : `Nothing ready to post. Fix the problems with Edit.`}</div>
                  {(busy === 'post' || done > 0) && progressOf > 0 && (
                    <div className="mt-2 h-2 rounded-full bg-surface-raised overflow-hidden" role="progressbar" aria-valuemin={0} aria-valuemax={progressOf} aria-valuenow={done}>
                      <div className="h-full bg-primary transition-all" style={{ width: `${Math.round((done / progressOf) * 100)}%` }} /></div>)}
                </div>
                {toPost > 0 && (
                  <button type="button" onClick={() => post()} disabled={!!busy}
                    className="inline-flex items-center gap-2 px-5 py-2.5 rounded-lg bg-primary hover:bg-primary-hover text-white font-bold disabled:opacity-50">
                    {busy === 'post' ? `Posting ${done} of ${progressOf}...` : batch.status === 'posting' ? `Continue: post ${toPost} more` : `Post ${toPost} to Tally`}</button>)}
                {busy === 'post' && <button type="button" onClick={() => { stop.current = true; }} className="px-3 py-2 rounded-lg border border-border font-semibold">Pause</button>}
                {!busy && toRetry > 0 && (
                  <button type="button" onClick={() => post(true)} className="px-4 py-2.5 rounded-lg border border-border font-semibold hover:bg-surface-raised">Try the {toRetry} not posted again</button>)}
              </>)}
            {posted > 0 && (
              <button type="button" onClick={() => downloadFile(`/imports/${batch.id}/result`, {}, 'Import_result.xlsx').catch(async (e) => error('Download failed', await downloadError(e, '')))}
                className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-lg border border-border font-semibold hover:bg-surface-raised"><Download className="w-4 h-4" /> Result file</button>)}
            {canUndo && !busy && (
              <button type="button" onClick={() => setAskUndo(true)}
                className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-lg border border-error/40 text-error font-semibold hover:bg-error/5"><RotateCcw className="w-4 h-4" /> Undo this import</button>)}
          </section>
          {batch.undo && batch.undo.kept.length > 0 && (
            <div className="rounded-xl border border-warn/40 bg-warn/10 p-3 text-sm" role="status">
              <b>Not deleted:</b><ul className="mt-1 list-disc pl-5">{batch.undo.kept.map((k) => <li key={k}>{k}</li>)}</ul></div>)}

          {(batch.new_names || []).length > 0 && batch.status !== 'undone' && (
            <NewNamesPanel kind={kind} names={batch.new_names || []} groups={batch.party_groups || []} onDecide={decide} onCreateAll={createAll} />)}

          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Show">
            {([['all', 'All'], ['ready', 'Ready'], ['check', 'Check'], ['new', 'New'], ['problem', 'Problem'], ['done', 'Posted / not posted']] as [typeof filter, string][]).map(([k, t]) => (
              <button key={k} type="button" aria-pressed={filter === k} onClick={() => setFilter(k)}
                className={`px-3 py-1.5 rounded-lg text-xs font-bold border ${filter === k ? 'bg-primary text-white border-primary' : 'border-border text-text-muted hover:text-text'}`}>{t}</button>))}
          </div>

          <section className="rounded-xl border border-border bg-surface overflow-hidden" aria-label="Rows">
            <div className="overflow-x-auto"><table className="w-full text-sm">
              <thead className="bg-surface-raised text-text-muted"><tr>
                <th className="px-3 py-2.5 text-left font-semibold w-8"><span className="sr-only">Post</span></th>
                <th className="px-3 py-2.5 text-left font-semibold">Rows</th><th className="px-3 py-2.5 text-left font-semibold">Date</th>
                <th className="px-3 py-2.5 text-left font-semibold">{isSupplier(kind) ? 'Supplier' : 'Customer'}</th>
                <th className="px-3 py-2.5 text-left font-semibold">{NUMBER[kind]}</th>
                <th className="px-3 py-2.5 text-right font-semibold">{isMoney(kind) ? 'Amount' : 'Total'}</th>
                <th className="px-3 py-2.5 text-left font-semibold">What TallyFlow found</th><th className="px-3 py-2.5" /></tr></thead>
              <tbody>
                {shown.map((d) => {
                  const p = d.result.preview;
                  const open_ = ['waiting', 'failed'].includes(d.status);
                  return (
                    <tr key={d.id} className={`border-t border-border align-top ${!d.include ? 'opacity-50' : ''}`} data-testid="import-row">
                      <td className="px-3 py-2">{open_ && d.label !== 'problem' && (
                        <input type="checkbox" checked={d.include} aria-label={`Post ${d.data.ref || 'row ' + d.rows[0]}`} onChange={(e) => change(d, { include: e.target.checked })} />)}</td>
                      <td className="px-3 py-2 font-mono text-xs text-text-muted">{d.rows.length > 1 ? `${d.rows[0]}-${d.rows[d.rows.length - 1]}` : d.rows[0]}</td>
                      <td className="px-3 py-2 font-mono whitespace-nowrap">{dmy(d.data.date)}</td>
                      <td className="px-3 py-2"><div className="font-semibold text-text">{p?.party || d.data.party || '-'}</div>
                        {d.data.lines.length > 1 && <div className="text-2xs text-text-muted">{d.data.lines.length} lines</div>}
                        {(p?.gstin || d.data.gstin) && <div className="text-2xs font-mono text-text-muted">GSTIN {p?.gstin || d.data.gstin}</div>}
                        {d.data.mode && <div className="text-2xs text-text-muted">{d.data.mode}{d.data.mode !== 'Cash' && d.data.bank_account ? ` · ${d.data.bank_account}` : ''}</div>}</td>
                      <td className="px-3 py-2 font-mono text-xs">{d.result.ref || d.data.ref || <span className="text-text-muted">{kind === 'receipt' ? 'on account' : kind === 'payment' ? '-' : 'next number'}</span>}</td>
                      <td className="px-3 py-2 text-right font-mono whitespace-nowrap">{p ? formatINR(p.total) : '-'}
                        {p?.gst ? <div className="text-2xs text-text-muted">{d.data.gst_kind === 'inter' ? 'IGST' : 'CGST + SGST'} {formatINR(p.gst)}</div> : null}
                        {p?.tds_text ? <div className="text-2xs text-text-muted">{p.tds_text}</div> : null}</td>
                      <td className="px-3 py-2 min-w-[260px]">
                        {d.status === 'waiting' ? <span className={`inline-block px-2 py-0.5 rounded-full border text-2xs font-bold ${LABEL[d.label].cls}`}>{LABEL[d.label].text}</span>
                          : <span className={`inline-block px-2 py-0.5 rounded-full border text-2xs font-bold ${d.status === 'posted' || d.status === 'pending' ? LABEL.ready.cls : d.status === 'failed' ? LABEL.problem.cls : 'border-border text-text-muted'}`}>
                            {STATUS[d.status] || d.status}{d.result.voucher_no ? ` · Vch ${d.result.voucher_no}` : ''}</span>}
                        {d.status === 'failed' && d.result.message && <div className="text-xs text-error mt-1">{d.result.message}</div>}
                        {d.result.undo_error && <div className="text-xs text-warn mt-1">Not undone: {d.result.undo_error}</div>}
                        {open_ && d.messages.filter((m) => m.level !== 'info' || d.label !== 'ready').map((m, i) => (
                          <div key={i} className={`text-xs mt-1 ${m.level === 'problem' ? 'text-error' : m.level === 'check' ? 'text-warn' : m.level === 'new' ? 'text-info' : 'text-text-muted'}`}>• {m.text}</div>))}
                      </td>
                      <td className="px-3 py-2 text-right whitespace-nowrap">
                        <div className="inline-flex items-center gap-1.5">
                          {open_ && d.label === 'problem' && (
                            <button type="button" onClick={() => change(d, { skip: true })} aria-label={`Skip ${d.data.ref || 'row ' + d.rows[0]}`}
                              title="Skip this row (e.g. already in Tally)"
                              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-border text-text-muted text-xs font-bold hover:text-text hover:bg-surface-raised">
                              Skip
                            </button>
                          )}
                          {open_ && (
                            <button type="button" onClick={() => setEditing(d)} aria-label={`Edit ${d.data.ref || 'row ' + d.rows[0]}`}
                              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-border text-xs font-bold hover:bg-surface-raised"><Edit2 className="w-3 h-3" /> Edit</button>
                          )}
                          {d.status === 'skipped' && batch.status !== 'undone' && (
                            <button type="button" onClick={() => change(d, { skip: false })} aria-label={`Restore ${d.data.ref || 'row ' + d.rows[0]}`}
                              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-border text-xs font-bold hover:bg-surface-raised">
                              <RotateCcw className="w-3 h-3" /> Restore
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>);
                })}
                {shown.length === 0 && <tr><td colSpan={8} className="p-6 text-center text-text-muted">Nothing here.</td></tr>}
              </tbody></table></div>
          </section>
          {batch.status === 'done' && (c.failed || 0) === 0 && toPost === 0 && (
            <div className="flex items-center gap-2 rounded-xl border border-success/40 bg-success/10 p-3 text-sm font-semibold" role="status">
              <CheckCircle2 className="w-4 h-4 text-success" /> Finished. The {word}s are in Tally and in TallyFlow's records, the same as typed ones.</div>)}
          {(c.problem || 0) > 0 && batch.status !== 'undone' && (
            <p className="flex items-center gap-1.5 text-xs text-text-muted"><AlertTriangle className="w-3.5 h-3.5 text-warn" /> Problem rows are never posted. Fix them with Edit, click Skip to ignore a duplicate, or correct the Excel and upload it again.</p>)}
        </>
      )}
    </div>
  );
};

const input = 'w-full bg-background border border-border text-text text-sm rounded-lg px-3 py-2 focus:outline-none focus:border-primary';
const lbl = 'block text-xs font-semibold text-text-muted mb-1';

/** Fix one bill / invoice of an import: its own fields and its lines. Saved data is checked again at once. */
export const EditDocModal: React.FC<{ kind: Kind; company: string; doc: ImportDocRow; onClose: () => void; onSave: (data: Partial<ImportDocData>) => void }> = ({ kind, company, doc, onClose, onSave }) => {
  const [d, setD] = useState<ImportDocData>(() => JSON.parse(JSON.stringify(doc.data)));
  const masters = useQuery<{ vendors?: string[]; customers?: string[]; items?: string[]; income_ledgers?: string[]; groups?: string[]; bank_ledgers?: string[] }>({
    queryKey: ['masters', company], queryFn: async () => (await api.get('/masters', { params: { company } })).data, enabled: !!company, staleTime: 30000,
  });
  const names = (isSupplier(kind) ? masters.data?.vendors : masters.data?.customers) || [];
  const banks = masters.data?.bank_ledgers || [];
  const setLine = (i: number, k: keyof ImportLine, v: unknown) => setD((x) => ({ ...x, lines: x.lines.map((l, j) => (j === i ? { ...l, [k]: v } : l)) }));
  const num = (v: string) => (v.trim() === '' ? null : Number(v));
  const lineGst = (l: ImportLine) => l.gst_amount ?? Math.round((l.amount || 0) * (l.gst_rate || 0)) / 100;
  // the amount changed: its GST is worked out again from the rate
  const setAmount = (i: number, v: number | null) => setD((x) => ({ ...x, lines: x.lines.map((l, j) => (j === i ? { ...l, amount: v, gst_amount: null } : l)) }));
  const setGst = (i: number, kind: 'intra' | 'inter', gst: number | null) => setD((x) => ({ ...x, gst_kind: kind,
    lines: x.lines.map((l, j) => (j === i ? { ...l, gst_amount: gst, gst_rate: usualRate(l.amount || 0, gst || 0), gst_error: undefined, gst_file: undefined } : l)) }));
  const save = (e: React.FormEvent) => {
    e.preventDefault();
    if (isMoney(kind)) {
      onSave({ date: d.date, party: d.party.trim(), ref: d.ref.trim(), amount: d.amount ?? null, mode: d.mode || '', bank_account: (d.bank_account || '').trim(),
        instrument_ref: (d.instrument_ref || '').trim(), instrument_date: d.instrument_date || null,
        ...(kind === 'receipt' ? { tds_amount: d.tds_amount ?? null, writeoff_amount: d.writeoff_amount ?? null, roundoff_amount: d.roundoff_amount ?? null } : {}) });
      return;
    }
    const out: Partial<ImportDocData> = { date: d.date, party: d.party.trim(), ref: d.ref.trim(), gst_kind: d.gst_kind, credit_days: d.credit_days, lines: d.lines, gstin: (d.gstin || '').trim() };
    if (kind === 'bill') out.tds = d.tds; else out.customer_group = d.customer_group;
    onSave(out);
  };
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/60 p-4" role="dialog" aria-modal="true" aria-label={`Edit ${WORD[kind]}`}>
      <form onSubmit={save} className="w-full max-w-4xl max-h-[90vh] overflow-y-auto bg-surface border border-border rounded-xl shadow-xl">
        <div className="flex items-center justify-between px-5 py-3.5 border-b border-border">
          <h3 className="font-bold text-sm text-text">Edit {WORD[kind]} (rows {doc.rows.join(', ')})</h3>
          <button type="button" onClick={onClose} className="p-1 text-text-muted hover:text-text" aria-label="Close"><X className="w-4 h-4" /></button>
        </div>
        <div className="p-5 space-y-4 text-sm">
          {doc.messages.filter((m) => m.level !== 'info').length > 0 && (
            <ul className="rounded-lg border border-warn/40 bg-warn/10 p-3 text-xs space-y-1">{doc.messages.filter((m) => m.level !== 'info').map((m, i) => <li key={i}>• {m.text}</li>)}</ul>)}
          <datalist id="import-names">{names.map((n) => <option key={n} value={n} />)}</datalist>
          <div className="grid gap-3 sm:grid-cols-4">
            <label><span className={lbl}>Date</span><input type="date" aria-label="Date" value={d.date || ''} onChange={(e) => setD({ ...d, date: e.target.value || null })} className={input} /></label>
            <label className="sm:col-span-2"><span className={lbl}>{isSupplier(kind) ? 'Supplier (as in Tally)' : 'Customer'}</span>
              <input list="import-names" aria-label={isSupplier(kind) ? 'Supplier' : 'Customer'} value={d.party} onChange={(e) => setD({ ...d, party: e.target.value })} className={input} /></label>
            <label><span className={lbl}>{kind === 'invoice' ? 'Invoice no (empty = next)' : kind === 'receipt' ? 'Invoice no (empty = on account)' : 'Bill no'}</span><input aria-label="Number" value={d.ref} onChange={(e) => setD({ ...d, ref: e.target.value })} className={`${input} font-mono`} /></label>
            {isMoney(kind) ? (<>
              <label><span className={lbl}>Amount</span><input type="number" step="0.01" aria-label="Amount" value={d.amount ?? ''} onChange={(e) => setD({ ...d, amount: num(e.target.value) })} className={`${input} text-right font-mono`} /></label>
              <label><span className={lbl}>Paid by</span>
                <select aria-label="Paid by" value={d.mode || ''} onChange={(e) => setD({ ...d, mode: e.target.value })} className={input}>
                  <option value="">-</option><option value="Cash">Cash</option><option value="UPI">UPI</option><option value="Bank Cheque">Cheque</option><option value="Net Banking (NEFT)">NEFT / RTGS</option></select></label>
              <label className="sm:col-span-2"><span className={lbl}>Bank account</span>
                <select aria-label="Bank account" value={d.bank_account || ''} disabled={d.mode === 'Cash'} onChange={(e) => setD({ ...d, bank_account: e.target.value })} className={input}>
                  <option value="">-</option>{d.bank_account && !banks.includes(d.bank_account) && <option value={d.bank_account}>{d.bank_account}</option>}
                  {banks.map((b) => <option key={b} value={b}>{b}</option>)}</select></label>
              <label><span className={lbl}>UTR / cheque no</span><input aria-label="UTR or cheque number" value={d.instrument_ref || ''} onChange={(e) => setD({ ...d, instrument_ref: e.target.value })} className={`${input} font-mono`} /></label>
              <label><span className={lbl}>Cheque date</span><input type="date" aria-label="Cheque date" value={d.instrument_date || ''} onChange={(e) => setD({ ...d, instrument_date: e.target.value || null })} className={input} /></label>
              {kind === 'receipt' && ([['tds_amount', 'TDS deducted'], ['writeoff_amount', 'Written off'], ['roundoff_amount', 'Rounded off']] as const).map(([k, t]) => (
                <label key={k}><span className={lbl}>{t}</span><input type="number" step="0.01" aria-label={t} value={d[k] ?? ''} onChange={(e) => setD({ ...d, [k]: num(e.target.value) })} className={input} /></label>))}
            </>) : (<>
            <label><span className={lbl}>Credit days</span><input type="number" min={0} max={365} aria-label="Credit days" value={d.credit_days ?? ''} onChange={(e) => setD({ ...d, credit_days: num(e.target.value) })} className={input} /></label>
            <label><span className={lbl}>GST number</span><input aria-label="GST number" value={d.gstin || ''} maxLength={15} onChange={(e) => setD({ ...d, gstin: e.target.value.toUpperCase() })} className={`${input} font-mono`} /></label>
            {kind === 'invoice' && <label className="sm:col-span-2"><span className={lbl}>New customer group</span>
              <input aria-label="New customer group" value={d.customer_group || ''} onChange={(e) => setD({ ...d, customer_group: e.target.value })} className={input} /></label>}
            </>)}
          </div>
          {!isMoney(kind) && (
          <div>
            <div className={lbl}>Lines: item, amount before GST, and either CGST + SGST or IGST</div>
            <table className="w-full text-xs">
              <thead className="text-2xs uppercase text-text-muted"><tr><th /><th /><th className="text-right pr-2">Amount</th><th className="text-right pr-2">CGST ₹</th><th className="text-right pr-2">SGST ₹</th><th className="text-right pr-2">IGST ₹</th><th /></tr></thead>
              <tbody>
              {d.lines.map((l, i) => (
                <tr key={i}>
                  <td className="pr-2 py-1"><input aria-label={`Line ${i + 1} ${kind === 'bill' ? 'item' : 'sales ledger'}`} value={(kind === 'bill' ? l.item : l.ledger) || ''}
                    onChange={(e) => setLine(i, kind === 'bill' ? 'item' : 'ledger', e.target.value)} className={input} placeholder={kind === 'bill' ? 'Item' : 'Sales ledger'} /></td>
                  <td className="pr-2 py-1"><input aria-label={`Line ${i + 1} ${kind === 'bill' ? 'group' : 'description'}`} value={(kind === 'bill' ? l.group : l.description) || ''}
                    onChange={(e) => setLine(i, kind === 'bill' ? 'group' : 'description', e.target.value)} className={input} placeholder={kind === 'bill' ? 'Tally group' : 'Description'} /></td>
                  <td className="pr-2 py-1 w-32"><input type="number" step="0.01" aria-label={`Line ${i + 1} amount`} value={l.amount ?? ''} onChange={(e) => setAmount(i, num(e.target.value))} className={`${input} text-right font-mono`} placeholder="Before GST" /></td>
                  <ImportGstCells line={i + 1} kind={d.gst_kind || 'intra'} gst={lineGst(l)} asTyped={l.gst_file} onType={(k, g) => setGst(i, k, g)} />
                  <td className="py-1 w-8">{d.lines.length > 1 && <button type="button" aria-label={`Remove line ${i + 1}`} onClick={() => setD({ ...d, lines: d.lines.filter((_, j) => j !== i) })} className="p-1.5 text-text-muted hover:text-error"><X className="w-3.5 h-3.5" /></button>}</td>
                </tr>))}
            </tbody></table>
          </div>
          )}
          {kind === 'bill' && (
            <div className="grid gap-3 sm:grid-cols-4">
              <label><span className={lbl}>TDS</span>
                <select aria-label="TDS" value={d.tds?.mode || ''} onChange={(e) => setD({ ...d, tds: { ...(d.tds || { section: '', rate: null, reason: '' }), mode: e.target.value || null } })} className={input}>
                  <option value="">-</option><option value="DEDUCT">Deduct</option><option value="EXEMPT">Exempt</option><option value="NOT_APPLICABLE">Not applicable</option></select></label>
              <label><span className={lbl}>TDS section code</span><input aria-label="TDS section code" value={d.tds?.section || ''} onChange={(e) => setD({ ...d, tds: { ...(d.tds || { mode: null, rate: null, reason: '' }), section: e.target.value } })} className={input} placeholder="393(1) Sl. 6(i)(b)" /></label>
              <label><span className={lbl}>TDS rate % (in force)</span><input type="number" step="0.01" aria-label="TDS rate" value={d.tds?.rate ?? ''} onChange={(e) => setD({ ...d, tds: { ...(d.tds || { mode: null, section: '', reason: '' }), rate: num(e.target.value) } })} className={input} /></label>
              <label><span className={lbl}>Why TDS does not apply</span><input aria-label="Why no TDS" value={d.tds?.reason || ''} onChange={(e) => setD({ ...d, tds: { ...(d.tds || { mode: null, section: '', rate: null }), reason: e.target.value } })} className={input} /></label>
            </div>)}
        </div>
        <div className="flex justify-end gap-2 px-5 py-3.5 border-t border-border">
          <button type="button" onClick={onClose} className="px-4 py-2 text-sm font-semibold border border-border rounded-lg text-text hover:bg-surface-raised">Cancel</button>
          <button type="submit" className="px-4 py-2 text-sm font-bold rounded-lg bg-primary hover:bg-primary-hover text-white">Save and check again</button>
        </div>
      </form>
    </div>
  );
};

/** Names in the file that are not in Tally: one decision per name (use an existing name, or create it) for every bill / invoice that has it. */
/** A new customer / supplier that can be created with the others in one click: nothing like it in Tally or elsewhere in the file. */
const safeToCreate = (n: NewName) => n.kind === 'party' && !n.create && !n.similar.length && !n.lookalike && !(n.twins || []).length;

export const NewNamesPanel: React.FC<{ kind: Kind; names: NewName[]; groups: string[]; onDecide: (b: Record<string, unknown>) => void;
  onCreateAll?: (group: string) => void }> = ({ kind, names, groups, onDecide, onCreateAll }) => {
  const open = names.filter((n) => !n.create || (n.lookalike && !n.confirm_similar)).length;
  const safe = names.filter(safeToCreate);
  const [group, setGroup] = useState(groups[0] || '');
  const [asking, setAsking] = useState(false);
  const who = kind === 'bill' ? 'supplier' : 'customer';
  const rest = names.filter((n) => !n.create && !safeToCreate(n)).length;
  return (
    <section className="rounded-xl border border-info/40 bg-info/5 p-4 text-sm space-y-3" aria-label="New names">
      <div>
        <h3 className="font-bold text-text">New names: not in Tally ({names.length}{open ? `, ${open} to decide` : ''})</h3>
        <p className="text-xs text-text-muted">Decide once for each name; it applies to every {WORD[kind]} that uses it. A spelling mistake would make a second {kind === 'bill' ? 'supplier' : 'customer'}, so pick the existing name when it is the same.</p>
      </div>
      {onCreateAll && safe.length > 0 && (
        <div className="rounded-lg border border-primary/40 bg-primary/5 p-3 space-y-2" data-testid="create-all">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-semibold text-text">{safe.length} new {who}{safe.length === 1 ? '' : 's'} have no similar name in Tally or in this file.</span>
            <select aria-label="Group for all" value={group} onChange={(e) => setGroup(e.target.value)} className="bg-background border border-border rounded-lg px-2 py-1.5 text-xs">
              {groups.map((g) => <option key={g} value={g}>{g}</option>)}</select>
            <button type="button" onClick={() => setAsking(true)}
              className="px-3 py-1.5 rounded-lg bg-primary hover:bg-primary-hover text-white text-xs font-bold">Create all {safe.length} in Tally</button>
          </div>
          {rest > 0 && <p className="text-xs text-text-muted">{rest} other name{rest === 1 ? '' : 's'} look like a name in Tally or in this file: decide {rest === 1 ? 'it' : 'those'} one by one below.</p>}
          {asking && (
            <div role="dialog" aria-label="Create all new names" className="rounded-lg border border-border bg-surface p-3 space-y-2">
              <p className="text-sm font-semibold text-text">Create {safe.length} {who}{safe.length === 1 ? '' : 's'} under {group}?</p>
              <p className="max-h-32 overflow-y-auto text-xs text-text-muted">{safe.map((n) => n.name).join(', ')}</p>
              <p className="text-xs text-text-muted">They are created in Tally when the {WORD[kind]}s are posted. Until then you can still change any of them.</p>
              <div className="flex gap-2">
                <button type="button" onClick={() => { setAsking(false); onCreateAll(group); }}
                  className="px-3 py-1.5 rounded-lg bg-primary hover:bg-primary-hover text-white text-xs font-bold">Yes, create {safe.length}</button>
                <button type="button" onClick={() => setAsking(false)} className="px-3 py-1.5 rounded-lg border border-border text-xs font-bold">Cancel</button>
              </div>
            </div>)}
        </div>)}
      {names.map((n) => <NewNameRow key={n.key} kind={kind} n={n} groups={groups} onDecide={onDecide} />)}
    </section>
  );
};

const NewNameRow: React.FC<{ kind: Kind; n: NewName; groups: string[]; onDecide: (b: Record<string, unknown>) => void }> = ({ kind, n, groups, onDecide }) => {
  const [group, setGroup] = useState(n.group || groups[0] || '');
  const [pan, setPan] = useState(n.pan || '');
  const [same, setSame] = useState(!!n.confirm_similar);
  const what = n.kind === 'ledger' ? 'Sales ledger' : kind === 'bill' ? 'Supplier' : 'Customer';
  const done = !!n.create && (!n.lookalike || !!n.confirm_similar);
  const base = { kind: n.kind, name: n.name };
  return (
    <div className="rounded-lg border border-border bg-surface p-3" data-testid="new-name">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div><span className="text-2xs font-bold uppercase text-text-muted">{what}</span>{' '}
          <b className="text-text">{n.name}</b> <span className="text-xs text-text-muted">· in {n.docs} {WORD[kind]}{n.docs === 1 ? '' : 's'}</span></div>
        {done ? (
          <span className="flex items-center gap-2 text-xs"><span className="font-bold text-success">Will be created in Tally{n.kind === 'party' && n.group ? ` · ${n.group}` : ''}{n.pan ? ` · PAN ${n.pan}` : ''}</span>
            <button type="button" onClick={() => onDecide({ ...base, action: 'undo' })} className="underline text-text-muted">Change</button></span>
        ) : <span className="text-xs font-bold text-info">To decide</span>}
      </div>
      {!done && (n.twins || []).length > 0 && (
        <div className="mt-2 rounded-lg border border-warn/40 bg-warn/5 p-2 text-xs space-y-1.5" data-testid="twins">
          <div className="font-semibold text-warn">Also in this file, spelt differently: {(n.twins || []).map((t) => `“${t}”`).join(', ')}. If it is the same {what.toLowerCase()}, use one spelling.</div>
          <div className="flex flex-wrap gap-1.5">{(n.twins || []).map((t) => (
            <button key={t} type="button" onClick={() => onDecide({ ...base, action: 'merge', use: t })}
              className="px-2.5 py-1 rounded-lg border border-primary/40 text-primary font-bold hover:bg-primary/10">Write it as “{t}”</button>))}</div>
        </div>)}
      {!done && (
        <div className="mt-2 grid gap-3 md:grid-cols-2">
          <div>
            <div className="text-xs font-semibold text-text-muted mb-1">Same as a name in Tally?</div>
            {n.similar.length === 0 ? <div className="text-xs text-text-muted">No similar name in Tally.</div> : (
              <div className="flex flex-wrap gap-1.5">{n.similar.map((s) => (
                <button key={s} type="button" onClick={() => onDecide({ ...base, action: 'use', use: s })}
                  className="px-2.5 py-1 rounded-lg border border-primary/40 text-primary text-xs font-bold hover:bg-primary/10">Use “{s}”</button>))}</div>)}
          </div>
          <div className="space-y-1.5">
            <div className="text-xs font-semibold text-text-muted">Or create it in Tally</div>
            {n.kind === 'party' && (
              <div className="flex flex-wrap gap-2">
                <select aria-label={`Group for ${n.name}`} value={group} onChange={(e) => setGroup(e.target.value)} className="bg-background border border-border rounded-lg px-2 py-1.5 text-xs">
                  {groups.map((g) => <option key={g} value={g}>{g}</option>)}</select>
                {kind === 'bill' && <input aria-label={`PAN of ${n.name}`} value={pan} maxLength={10} onChange={(e) => setPan(e.target.value.toUpperCase())}
                  placeholder="PAN (for TDS)" className="w-32 bg-background border border-border rounded-lg px-2 py-1.5 text-xs font-mono" />}
              </div>)}
            {n.lookalike && (
              <label className="flex items-start gap-1.5 text-xs text-warn font-semibold">
                <input type="checkbox" checked={same} onChange={(e) => setSame(e.target.checked)} className="mt-0.5" />
                It looks like “{n.lookalike}” (already in Tally). Yes, this is a different {what.toLowerCase()}.</label>)}
            <button type="button" disabled={!!n.lookalike && !same}
              onClick={() => onDecide({ ...base, action: 'create', ...(n.kind === 'party' ? { group } : {}), ...(pan.trim() ? { pan: pan.trim() } : {}), confirm_similar: same })}
              className="px-3 py-1.5 rounded-lg bg-primary hover:bg-primary-hover text-white text-xs font-bold disabled:opacity-50">Create “{n.name}” in Tally</button>
          </div>
        </div>)}
    </div>
  );
};
