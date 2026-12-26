import React, { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, CheckCircle2, Download, IndianRupee, Receipt } from 'lucide-react';
import { api } from '../services/api';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import { useCompanies } from '../components/Common/useCompanies';
import { CompanyOptions } from '../components/Common/CompanyOptions';
import { PageHeader } from '../components/Common/PageHeader';
import { StatCard } from '../components/Common/StatCard';
import { ListSearch, Pager, pageOf } from '../components/Common/Pager';
import { downloadError, downloadFile } from '../utils/download';
import { formatINR } from '../utils/formatters';
import { PayGstModal } from '../components/Gst/PayGstModal';
import { GstFixModal } from '../components/Gst/GstFixModal';

type Heads = { CGST: number; SGST: number; IGST: number };
interface Month { month: string; output: Heads; input: Heads; output_total: number; input_total: number; net: number }
interface RateRow { side: 'output' | 'input'; rate: number | null; taxable: number; CGST: number; SGST: number; IGST: number; gst: number; count: number }
interface Vch { date: string; type: string; number: string; ref: string; party: string; gstin?: string; side: 'output' | 'input'; return: boolean; taxable: number; CGST: number; SGST: number; IGST: number; gst: number; rate: number | null }
export interface GstReport {
  company: string; date_from: string; date_to: string;
  totals: { output: number; input: number; net: number; vouchers: number; output_heads: Heads; input_heads: Heads };
  months: Month[]; by_rate: RateRow[]; vouchers: Vch[]; checks: { kind: string; text: string; date?: string; party?: string; ref?: string; gst?: number }[];
  settlements?: { date: string; type: string; number: string; ref: string; gst: number }[];   // GST payments / set-offs: left out
}

const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const dmy = (s: string) => (s && s.length === 10 ? `${s.slice(8, 10)}-${s.slice(5, 7)}-${s.slice(0, 4)}` : s);
const monthName = (m: string) => new Date(Number(m.slice(0, 4)), Number(m.slice(5, 7)) - 1, 1).toLocaleDateString('en-IN', { month: 'short', year: 'numeric' });

/** Period presets: the GST return is monthly (GSTR-3B) or quarterly. */
export function period(kind: 'this' | 'last' | 'quarter' | 'year', today = new Date()): [string, string] {
  const y = today.getFullYear(), m = today.getMonth();
  if (kind === 'this') return [iso(new Date(y, m, 1)), iso(new Date(y, m + 1, 0))];
  if (kind === 'last') return [iso(new Date(y, m - 1, 1)), iso(new Date(y, m, 0))];
  if (kind === 'quarter') { const q = Math.floor(((m + 9) % 12) / 3); const start = (3 + q * 3) % 12; const sy = start > m ? y - 1 : y; return [iso(new Date(sy, start, 1)), iso(new Date(sy, start + 3, 0))]; }
  const fy = m >= 3 ? y : y - 1;
  return [iso(new Date(fy, 3, 1)), iso(new Date(fy + 1, 2, 31))];
}

/** GST collected on sales and paid on purchases, month by month, read from the vouchers in Tally. */
export const GstPage: React.FC = () => {
  const { hasPermission } = useAuth();
  const { error, success } = useToast();
  const qc = useQueryClient();
  const [payMonth, setPayMonth] = useState<string | null>(null);
  const [fixBill, setFixBill] = useState<{ supplier: string; ref: string } | null>(null);   // GST inside a bill's item amount
  const { companies, company, setCompany } = useCompanies();
  const [preset, setPreset] = useState<'this' | 'last' | 'quarter' | 'year' | 'custom'>('last');
  const [[from, to], setRange] = useState<[string, string]>(() => period('last'));
  const [find, setFind] = useState('');
  const [side, setSide] = useState<'' | 'output' | 'input'>('');
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(25);
  const [busy, setBusy] = useState(false);
  const allowed = hasPermission('reports');

  const q = useQuery<GstReport>({
    queryKey: ['gst-summary', company, from, to],
    queryFn: async () => (await api.get('/reports/gst-summary', { params: { company, date_from: from, date_to: to } })).data,
    enabled: allowed && !!company && !!from && !!to && from <= to, retry: false,
  });
  const paidQ = useQuery<{ months: { month: string; cash: number; challan_no: string | null; paid_on: string | null }[] }>({
    queryKey: ['gst-payments', company],
    queryFn: async () => (await api.get('/reports/gst-payments', { params: { company } })).data,
    enabled: allowed && !!company, retry: false,
  });
  const paid = useMemo(() => new Map((paidQ.data?.months || []).map((m) => [m.month, m])), [paidQ.data]);
  const d = q.data;
  const rows = useMemo(() => {
    const f = find.trim().toLowerCase();
    return (d?.vouchers || []).filter((v) => (!side || v.side === side) && (!f || `${v.party} ${v.gstin || ''} ${v.number} ${v.ref} ${v.type}`.toLowerCase().includes(f)));
  }, [d, find, side]);
  const view = pageOf(rows, page, size);
  const choose = (k: 'this' | 'last' | 'quarter' | 'year') => { setPreset(k); setRange(period(k)); setPage(1); };
  const exportExcel = async () => {
    setBusy(true);
    try { await downloadFile('/reports/gst-summary', { company, date_from: from, date_to: to, format: 'xlsx' }, 'GST_summary.xlsx'); }
    catch (e) { error('Download failed', await downloadError(e, 'Could not make the Excel file.')); }
    finally { setBusy(false); }
  };

  if (!allowed) return <div className="p-8 text-center text-text-muted">The GST summary needs the Reports permission.</div>;
  const net = d?.totals.net ?? 0;
  const th = 'px-4 py-2.5 font-semibold', td = 'px-4 py-2.5';
  return (
    <div className="space-y-5">
      {fixBill && (
        <GstFixModal company={company} supplier={fixBill.supplier} billRef={fixBill.ref} onClose={() => setFixBill(null)}
          onDone={(msg) => { setFixBill(null); success('GST correction', msg); qc.invalidateQueries({ queryKey: ['gst-summary'] }); qc.invalidateQueries({ queryKey: ['gst-correction'] }); }} />
      )}
      {payMonth && (
        <PayGstModal company={company} month={payMonth} onClose={() => setPayMonth(null)}
          onDone={(msg) => { setPayMonth(null); success('GST', msg); qc.invalidateQueries({ queryKey: ['gst-payments'] }); qc.invalidateQueries({ queryKey: ['gst-summary'] }); qc.invalidateQueries({ queryKey: ['gst-pay'] }); }} />
      )}
      <PageHeader icon={Receipt} tone="info" title="GST Summary"
        subtitle="GST collected on sales (output) and paid on purchases (input), read from the vouchers in Tally. Check it with your GST return before filing."
        actions={
          <select value={company} onChange={(e) => setCompany(e.target.value)} aria-label="Company"
            className="bg-surface border border-border rounded-lg px-3 py-2 text-sm font-bold text-text focus:outline-none focus:border-primary">
            {companies.length === 0 && <option value="">No company open in Tally</option>}
            <CompanyOptions companies={companies} />
          </select>} />

      <div className="flex flex-wrap items-end gap-3 text-sm">
        <div className="flex rounded-lg border border-border overflow-hidden" role="group" aria-label="Period">
          {([['this', 'This month'], ['last', 'Last month'], ['quarter', 'This quarter'], ['year', 'This tax year']] as const).map(([k, t]) => (
            <button key={k} type="button" aria-pressed={preset === k} onClick={() => choose(k)}
              className={`px-4 py-2.5 font-semibold ${preset === k ? 'bg-primary text-white' : 'bg-surface text-text-muted hover:text-text'}`}>{t}</button>
          ))}
        </div>
        <label className="flex flex-col gap-1 text-xs font-bold text-text-muted">From
          <input type="date" aria-label="From" value={from} onChange={(e) => { setPreset('custom'); setRange([e.target.value, to]); }} className="bg-surface border border-border rounded-lg px-3 py-2 text-sm text-text" /></label>
        <label className="flex flex-col gap-1 text-xs font-bold text-text-muted">To
          <input type="date" aria-label="To" value={to} onChange={(e) => { setPreset('custom'); setRange([from, e.target.value]); }} className="bg-surface border border-border rounded-lg px-3 py-2 text-sm text-text" /></label>
        <button type="button" onClick={exportExcel} disabled={busy || !d}
          className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-lg border border-border bg-surface font-semibold text-text hover:bg-surface-raised disabled:opacity-50">
          <Download className="w-4 h-4" /> {busy ? 'Making...' : 'Excel'}</button>
      </div>

      {q.isFetching && !d && <div className="text-sm text-text-muted p-8 text-center">Reading the vouchers from Tally Prime...</div>}
      {q.isError && <div className="text-sm text-error p-4 border border-error/30 rounded-xl bg-error/5">{(q.error as any)?.response?.data?.detail || 'Could not read the vouchers from Tally Prime.'}</div>}

      {d && (
        <>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <StatCard label="Output GST (on sales)" tag="Collected" value={formatINR(d.totals.output)}
              sub={`CGST ${formatINR(d.totals.output_heads.CGST)} · SGST ${formatINR(d.totals.output_heads.SGST)} · IGST ${formatINR(d.totals.output_heads.IGST)}`} />
            <StatCard label="Input GST (on purchases)" tag="Paid" value={formatINR(d.totals.input)} tone="success"
              sub={`CGST ${formatINR(d.totals.input_heads.CGST)} · SGST ${formatINR(d.totals.input_heads.SGST)} · IGST ${formatINR(d.totals.input_heads.IGST)}`} />
            <StatCard label={net >= 0 ? 'Net GST to pay' : 'More input than output'} tag="Net" value={formatINR(Math.abs(net))} tone={net > 0.004 ? 'error' : 'success'}
              sub={net >= 0 ? 'Output less input, before credit brought forward' : 'Credit to carry forward, before adjustments'} />
          </div>

          {d.checks.length > 0 && (
            <section className="rounded-xl border border-warn/40 bg-warn/10 p-4 text-sm" aria-label="To check">
              <div className="flex items-center gap-2 font-bold text-text mb-1.5"><AlertTriangle className="w-4 h-4 text-warn" /> {d.checks.length} thing{d.checks.length === 1 ? '' : 's'} to check</div>
              <ul className="space-y-1.5 text-text">{d.checks.map((c, i) => (
                <li key={i} className="flex flex-wrap items-start justify-between gap-2"><span className="min-w-0 flex-1">• {c.text}</span>
                  {c.kind === 'inside' && c.party && c.ref && hasPermission('reports') && (
                    <button type="button" onClick={() => setFixBill({ supplier: c.party!, ref: c.ref! })}
                      className="shrink-0 px-3 py-1 rounded-lg bg-primary hover:bg-primary-hover text-white text-xs font-bold">Post GST correction</button>)}
                </li>))}</ul>
            </section>
          )}

          <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
            <section className="rounded-xl border border-border bg-surface overflow-hidden" aria-label="By month">
              <h3 className="px-4 py-3 border-b border-border font-bold text-text">By month</h3>
              <div className="overflow-x-auto"><table className="w-full text-sm">
                <thead className="bg-surface-raised text-text-muted"><tr>
                  <th className={`${th} text-left`}>Month</th><th className={`${th} text-right`}>Output</th><th className={`${th} text-right`}>Input</th><th className={`${th} text-right`}>Net</th><th className={`${th} text-right`}>Pay</th></tr></thead>
                <tbody>
                  {d.months.map((m) => (
                    <tr key={m.month} className="border-t border-border">
                      <td className={td}>{monthName(m.month)}</td>
                      <td className={`${td} text-right font-mono`} title={`CGST ${m.output.CGST} · SGST ${m.output.SGST} · IGST ${m.output.IGST}`}>{formatINR(m.output_total)}</td>
                      <td className={`${td} text-right font-mono text-success`} title={`CGST ${m.input.CGST} · SGST ${m.input.SGST} · IGST ${m.input.IGST}`}>{formatINR(m.input_total)}</td>
                      <td className={`${td} text-right font-mono font-bold ${m.net > 0.004 ? 'text-error' : 'text-success'}`}>{formatINR(m.net)}</td>
                      <td className={`${td} text-right whitespace-nowrap`}>
                        {paid.has(m.month) ? (
                          <button type="button" onClick={() => setPayMonth(m.month)} aria-label={`GST of ${monthName(m.month)} paid`}
                            title={paid.get(m.month)!.challan_no ? `Challan ${paid.get(m.month)!.challan_no}` : 'Set off from credit'}
                            className="inline-flex items-center gap-1 text-xs font-bold text-success hover:underline"><CheckCircle2 className="w-3.5 h-3.5" /> Paid</button>
                        ) : (
                          <button type="button" onClick={() => setPayMonth(m.month)} aria-label={`Pay GST of ${monthName(m.month)}`}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-primary hover:bg-primary-hover text-white text-xs font-bold"><IndianRupee className="w-3 h-3" /> Pay GST</button>
                        )}
                      </td>
                    </tr>))}
                  {d.months.length === 0 && <tr><td colSpan={5} className="p-6 text-center text-text-muted">No voucher with GST in this period.</td></tr>}
                </tbody></table></div>
            </section>
            <section className="rounded-xl border border-border bg-surface overflow-hidden" aria-label="By rate">
              <h3 className="px-4 py-3 border-b border-border font-bold text-text">By rate</h3>
              <div className="overflow-x-auto"><table className="w-full text-sm">
                <thead className="bg-surface-raised text-text-muted"><tr>
                  <th className={`${th} text-left`}>Side</th><th className={`${th} text-right`}>Rate</th><th className={`${th} text-right`}>Taxable value</th><th className={`${th} text-right`}>GST</th></tr></thead>
                <tbody>
                  {d.by_rate.map((r) => (
                    <tr key={`${r.side}${r.rate}`} className="border-t border-border">
                      <td className={td}>{r.side === 'output' ? 'Sales' : 'Purchases'} <span className="text-xs text-text-muted">({r.count})</span></td>
                      <td className={`${td} text-right`}>{r.rate != null ? `${r.rate}%` : 'unknown'}</td>
                      <td className={`${td} text-right font-mono`}>{formatINR(r.taxable)}</td>
                      <td className={`${td} text-right font-mono font-bold`}>{formatINR(r.gst)}</td>
                    </tr>))}
                  {d.by_rate.length === 0 && <tr><td colSpan={4} className="p-6 text-center text-text-muted">Nothing in this period.</td></tr>}
                </tbody></table></div>
            </section>
          </div>

          <section className="rounded-xl border border-border bg-surface overflow-hidden" aria-label="Vouchers">
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-b border-border">
              <h3 className="font-bold text-text">Vouchers with GST ({d.totals.vouchers})</h3>
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex rounded-lg border border-border overflow-hidden text-xs" role="group" aria-label="Side">
                  {([['', 'All'], ['output', 'Sales'], ['input', 'Purchases']] as const).map(([k, t]) => (
                    <button key={k || 'all'} type="button" aria-pressed={side === k} onClick={() => { setSide(k); setPage(1); }}
                      className={`px-3 py-1.5 font-semibold ${side === k ? 'bg-primary text-white' : 'bg-surface text-text-muted hover:text-text'}`}>{t}</button>))}
                </div>
                <ListSearch value={find} onChange={(v) => { setFind(v); setPage(1); }} placeholder="Search party or voucher..." label="Search vouchers" />
              </div>
            </div>
            <div className="overflow-x-auto"><table className="w-full text-sm">
              <thead className="bg-surface-raised text-text-muted"><tr>
                <th className={`${th} text-left`}>Date</th><th className={`${th} text-left`}>Voucher</th><th className={`${th} text-left`}>Party</th>
                <th className={`${th} text-right`}>Taxable</th><th className={`${th} text-right`}>CGST</th><th className={`${th} text-right`}>SGST</th>
                <th className={`${th} text-right`}>IGST</th><th className={`${th} text-right`}>Rate</th></tr></thead>
              <tbody>
                {view.rows.map((v) => (
                  <tr key={`${v.type}${v.number}${v.date}`} className="border-t border-border">
                    <td className={`${td} font-mono whitespace-nowrap`}>{dmy(v.date)}</td>
                    <td className={td}><span className={`text-xs font-bold px-2 py-0.5 rounded-full mr-1.5 ${v.side === 'output' ? 'bg-info/10 text-info' : 'bg-success/10 text-success'}`}>{v.side === 'output' ? 'Sale' : 'Purchase'}{v.return ? ' return' : ''}</span>
                      {v.type} {v.number}{v.ref && <span className="text-xs text-text-muted"> · {v.ref}</span>}</td>
                    <td className={td}>{v.party || '-'}
                      {v.party && <span className="block text-xs font-mono text-text-muted">{v.gstin ? `GSTIN ${v.gstin}` : 'GSTIN not added'}</span>}</td>
                    <td className={`${td} text-right font-mono`}>{formatINR(v.taxable)}</td>
                    <td className={`${td} text-right font-mono`}>{v.CGST ? formatINR(v.CGST) : '-'}</td>
                    <td className={`${td} text-right font-mono`}>{v.SGST ? formatINR(v.SGST) : '-'}</td>
                    <td className={`${td} text-right font-mono`}>{v.IGST ? formatINR(v.IGST) : '-'}</td>
                    <td className={`${td} text-right`}>{v.rate != null ? `${v.rate}%` : '-'}</td>
                  </tr>))}
                {rows.length === 0 && <tr><td colSpan={8} className="p-6 text-center text-text-muted">{find ? `Nothing matches "${find}".` : 'No voucher with GST in this period.'}</td></tr>}
              </tbody></table></div>
            <Pager total={rows.length} page={view.page} size={size} onPage={setPage} onSize={setSize} noun="vouchers" />
          </section>
          {(d.settlements || []).length > 0 && (
            <p className="text-xs text-text-muted" data-testid="gst-settlements">Left out: {d.settlements!.map((s) => `${s.type} ${s.number}`).join(', ')}. They pay GST or set credit off against it, so they are not GST on sales or purchases.</p>)}
          <p className="text-xs text-text-muted">A voucher counts when it has a CGST, SGST, UTGST or IGST ledger. A bill whose GST is inside the item amount has no such line: it is listed under "to check" when TallyFlow posted it.</p>
        </>
      )}
    </div>
  );
};
