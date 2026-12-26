import React, { useState, useRef, useEffect, useMemo } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import {
  FilePlus2,
  CheckCircle2,
  X,
  Building2,
  Calendar,
  Hash,
  Package,
  User,
  AlertCircle,
  FileText,
  Clock,
  Sparkles,
  ChevronDown,
  Check,
  Plus,
  Layers,
} from 'lucide-react';
import { CreateCompanyModal } from '../components/Modals/CreateCompanyModal';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import { OfflineNotice } from '../components/Pending/OfflineNotice';
import { AttachmentPicker } from '../components/Attachments/AttachmentPicker';
import { VoucherInfo } from '../components/Vouchers/VoucherInfo';
import { uploadFiles, useRefreshAttachments } from '../components/Attachments/attachments';
import api from '../services/api';
import { MastersData, PagedBillsResponse } from '../types';
import { TdsPanel, TdsPanelState } from '../components/Tds/TdsPanel';
import { checkPan, normalizePan } from '../utils/pan';
import { useTdsSettings } from '../components/Tds/useTds';
import { CompanyOptions } from '../components/Common/CompanyOptions';
import { PageHeader } from '../components/Common/PageHeader';
import { splitGst } from '../utils/gst';
import { GstBoxes, gstDiffers } from '../components/Gst/GstBoxes';
import { TypeOrPick } from '../components/Common/TypeOrPick';
import { PartyGstin } from '../components/Gst/PartyGstin';
import { cleanGstin, gstinOf, gstinProblem } from '../utils/gstin';
import { MASTER_GROUPS } from '../utils/masterLedgers';
import { BillLines, type BillLineDraft, emptyLine, lineParts, lineTotals, linesProblem, toPayload } from '../components/Bills/BillLines';

interface SimpleAutocompleteProps {
  label: string;
  value: string;
  onChange: (val: string) => void;
  options: string[];
  placeholder: string;
  icon?: React.ReactNode;
  required?: boolean;
  typeLabel?: string;
}

const SimpleAutocomplete: React.FC<SimpleAutocompleteProps> = ({
  label,
  value,
  onChange,
  options,
  placeholder,
  icon,
  required = false,
  typeLabel = 'Ledger',
}) => {
  const [isOpen, setIsOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setIsOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  const isExisting = options.some(
    (opt) => opt.toLowerCase() === value.trim().toLowerCase()
  );

  // If value is an exact match of an existing option, show all options on dropdown open
  // so the user can easily switch to another option without having to backspace first!
  const matches = value.trim() && !isExisting
    ? options.filter((opt) => opt.toLowerCase().includes(value.toLowerCase().trim()))
    : options;

  return (
    <div className="relative space-y-1" ref={containerRef}>
      <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold">
        {label} {required && <span className="text-error">*</span>}
      </label>

      <div className="relative flex items-center">
        {icon && (
          <div className="absolute left-3 text-text-muted pointer-events-none">
            {icon}
          </div>
        )}

        <input
          type="text"
          value={value}
          onChange={(e) => {
            onChange(e.target.value);
            setIsOpen(true);
          }}
          onFocus={() => setIsOpen(true)}
          placeholder={placeholder}
          required={required}
          className={`w-full bg-background border border-border text-text text-xs rounded py-2.5 focus:outline-none focus:border-primary transition-colors ${
            icon ? 'pl-9 pr-8' : 'px-3 pr-8'
          }`}
        />

        <div className="absolute right-2 flex items-center gap-1">
          {value && (
            <button
              type="button"
              onClick={() => {
                onChange('');
                setIsOpen(false);
              }}
              className="p-1 text-text-muted hover:text-text rounded-full transition-colors"
              title="Clear text"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={() => setIsOpen(!isOpen)}
            className="p-1 text-text-muted hover:text-text transition-colors"
            title="Toggle suggestions"
          >
            <ChevronDown
              className={`w-3.5 h-3.5 transition-transform duration-150 ${
                isOpen ? 'rotate-180 text-primary' : ''
              }`}
            />
          </button>
        </div>
      </div>

      {/* Helpful Status Tag */}
      <div className="flex items-center justify-between text-2xs min-h-[16px]">
        {value.trim() && isExisting && (
          <span className="text-success flex items-center gap-1 font-medium">
            <Check className="w-3 h-3" /> Existing in Tally Prime
          </span>
        )}
        {value.trim() && !isExisting && (
          <span className="text-primary flex items-center gap-1 font-medium">
            <Sparkles className="w-3 h-3 text-accent" /> New {typeLabel} (will auto-provision in Tally)
          </span>
        )}
      </div>

      {/* Autocomplete Suggestions Popup */}
      {isOpen && (
        <div className="absolute left-0 right-0 top-full mt-1 z-40 bg-surface border border-border rounded-lg shadow-xl max-h-48 overflow-y-auto">
          {matches.length > 0 ? (
            <>
              <div className="px-3 py-1.5 bg-surface-raised border-b border-border text-2xs text-text-muted font-semibold flex justify-between">
                <span>Matching Tally {typeLabel === 'Group' ? 'Groups' : 'Ledgers'} ({matches.length})</span>
                <span className="text-primary-light">Click to select or keep typing</span>
              </div>
              {matches.map((item) => (
                <div
                  key={item}
                  onMouseDown={() => {
                    onChange(item);
                    setIsOpen(false);
                  }}
                  className={`px-3 py-2 text-xs hover:bg-surface-raised cursor-pointer flex items-center justify-between transition-colors ${
                    item.toLowerCase() === value.trim().toLowerCase()
                      ? 'bg-primary/10 text-primary font-semibold'
                      : 'text-text'
                  }`}
                >
                  <span>{item}</span>
                  {item.toLowerCase() === value.trim().toLowerCase() && (
                    <Check className="w-3.5 h-3.5 text-primary shrink-0" />
                  )}
                </div>
              ))}
            </>
          ) : (
            <div className="p-3 text-xs text-text-muted">
              Press enter or keep typing. <strong className="text-primary font-semibold">&quot;{value.trim()}&quot;</strong> will auto-provision in Tally.
            </div>
          )}
        </div>
      )}
    </div>
  );
};

const DEFAULT_BILL_GROUPS = [
  'Fixed Assets',
  'Indirect Expenses',
  'Direct Expenses',
  'Duties & Taxes',
  'Purchase Accounts',
  'Current Assets',
  'Current Liabilities',
  'Capital Account',
];

export const AddBillPage: React.FC = () => {
  const queryClient = useQueryClient();
  const { selectedCompany, setSelectedCompany } = useAuth();
  const { error, success } = useToast();
  // Optional bill image / PDF; uploaded once when the bill is saved (reused if the save is retried)
  const [billFiles, setBillFiles] = useState<File[]>([]);
  const uploadedIds = useRef<{ key: string; ids: string[] } | null>(null);
  const refreshAttachments = useRefreshAttachments();

  const todayStr = new Date().toISOString().split('T')[0];

  // Form states
  const [vendor, setVendor] = useState('');
  const [ref, setRef] = useState('');
  const [item, setItem] = useState('');
  const [group, setGroup] = useState('Fixed Assets');
  const [amountTyped, setAmount] = useState('');   // what was typed: the bill total, or the amount before GST when GST is extra
  const [date, setDate] = useState(todayStr);
  const [creditDays, setCreditDays] = useState('');
  // TDS (only when an administrator switched it on for the company)
  const tdsSettings = useTdsSettings(selectedCompany);
  const tdsOn = !!tdsSettings.data?.enabled;
  // GST is typed as a percentage; the amount in the bill is worked out from it (GST is inside the bill amount).
  const [gstRate, setGstRate] = useState('');
  const [gstCustom, setGstCustom] = useState('');
  const [supplierPan, setSupplierPan] = useState('');
  const [newGstin, setNewGstin] = useState('');   // GST number typed for a supplier not yet in Tally
  const [panTick, setPanTick] = useState(0);
  const [gstKind, setGstKind] = useState<'intra' | 'inter'>('intra');   // CGST + SGST (same state) or IGST (other state)
  const gstPct = gstRate === 'custom' ? parseFloat(gstCustom) || 0 : parseFloat(gstRate) || 0;
  // GST included: the typed amount is the bill total and holds the GST. GST extra: the typed amount is before GST and the GST is added on top.
  const [gstExtra, setGstExtra] = useState(false);
  const money2 = (n: number) => Math.round(n * 100) / 100;
  const typedNum = parseFloat(amountTyped) || 0;
  const extraOn = gstExtra && gstPct > 0 && typedNum > 0;
  // CGST / SGST / IGST typed as printed on the bill (the line's GST); null: worked out from the %
  const [gstOver, setGstOver] = useState<number | null>(null);
  useEffect(() => { setGstOver(null); }, [gstRate, gstCustom, gstKind, gstExtra, amountTyped]);
  const autoGst = gstPct > 0 && typedNum > 0
    ? (extraOn ? money2(money2(typedNum * (1 + gstPct / 100)) - typedNum) : money2((typedNum * gstPct) / (100 + gstPct))) : 0;
  const singleGst = gstPct > 0 && typedNum > 0 ? gstOver ?? autoGst : 0;
  // A bill of several items / GST rates: the total and the GST come from its lines
  const [multi, setMulti] = useState(false);
  const [lines, setLines] = useState<BillLineDraft[]>([emptyLine(), emptyLine()]);
  const [linesIncluded, setLinesIncluded] = useState(false);   // the line amounts hold the GST
  const lt = lineTotals(lines, linesIncluded);
  const singleAmount = extraOn ? String(money2(typedNum + singleGst)) : amountTyped;
  const amount = multi ? (lt.total > 0 ? String(lt.total) : '') : singleAmount;   // the bill total that is posted
  const gst = multi ? (lt.gst > 0 ? String(lt.gst) : '')
    : gstPct > 0 && typedNum > 0 ? String(singleGst) : '';
  const [tdsState, setTdsState] = useState<TdsPanelState>({ ready: false, choice: null, decision: null });
  const [tdsPanelKey, setTdsPanelKey] = useState(0);

  const [touched, setTouched] = useState({
    vendor: false,
    ref: false,
    item: false,
    group: false,
    amount: false,
  });

  // Create Company Modal state
  const [isCreateCompanyOpen, setIsCreateCompanyOpen] = useState(false);

  // Standard clean Tally Groups (moved outside component to keep memo dependencies stable)

  // Success dialog state
  // Same supplier + bill number already in Tally: ask before posting it twice
  const [duplicateInfo, setDuplicateInfo] = useState<string | null>(null);

  const [savedBillInfo, setSavedBillInfo] = useState<{
    vendor: string;
    ref: string;
    item: string;
    group?: string;
    amount: number;
    company: string;
    queued?: boolean;
    tag?: string;
    vchNo?: string | null;
    vchType?: string | null;
    tallyId?: string | null;
    folder?: string | null;
    tds?: { outcome: string; tds_amount: number; net_payable: number; section: string } | null;
  } | null>(null);

  // Fetch loaded companies for selection
  const { data: companiesData } = useQuery<string[]>({
    queryKey: ['companies'],
    queryFn: async () => {
      const res = await api.get<any>('/companies');
      if (Array.isArray(res.data)) return res.data;
      if (res.data && Array.isArray(res.data.companies)) return res.data.companies;
      return [];
    },
    staleTime: 10000,
  });
  const companies: string[] = Array.isArray(companiesData)
    ? companiesData
    : (companiesData && Array.isArray((companiesData as any).companies)
        ? (companiesData as any).companies
        : []);

  // Automatically sync selectedCompany with first valid company on this PC
  useEffect(() => {
    if (companies && companies.length > 0) {
      if (!selectedCompany || !companies.includes(selectedCompany)) {
        setSelectedCompany(companies[0]);
      }
    }
  }, [companies, selectedCompany, setSelectedCompany]);

  // Fetch masters for selected company
  const { data: masters } = useQuery<MastersData>({
    queryKey: ['masters', selectedCompany],
    queryFn: async () => {
      const res = await api.get<MastersData>(
        `/masters?company=${encodeURIComponent(selectedCompany)}`
      );
      return res.data;
    },
    staleTime: 15000,
    enabled: !!selectedCompany,
  });

  // Fetch recent bills in this company for right-hand panel
  const { data: recentBillsData } = useQuery<PagedBillsResponse>({
    queryKey: ['unpaid_bills', selectedCompany, 1, 5],
    queryFn: async () => {
      const res = await api.get<PagedBillsResponse>(
        `/bills/unpaid?company=${encodeURIComponent(selectedCompany)}&page=1&page_size=5`
      );
      return res.data;
    },
    staleTime: 15000,
  });

  // Credit days (Settings > Credit days): the supplier's own, else the company default
  const { data: creditTerms } = useQuery<{ default: number; suppliers: Record<string, number> }>({
    queryKey: ['credit-days', selectedCompany],
    queryFn: async () => (await api.get('/settings/credit-days', { params: { company: selectedCompany } })).data,
    enabled: !!selectedCompany,
    staleTime: 60000,
  });
  const defaultCreditDays = useMemo(() => {
    if (!creditTerms) return null;
    const v = vendor.trim().toLowerCase();
    const own = Object.entries(creditTerms.suppliers || {}).find(([n]) => n.toLowerCase() === v);
    return own ? own[1] : creditTerms.default;
  }, [creditTerms, vendor]);
  const effectiveCreditDays = creditDays.trim() !== '' ? parseInt(creditDays, 10) : defaultCreditDays;
  const dueDateLabel = useMemo(() => {
    if (effectiveCreditDays == null || Number.isNaN(effectiveCreditDays) || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return '';
    const [y, m, d] = date.split('-').map(Number);
    const due = new Date(y, m - 1, d + effectiveCreditDays);
    return `${String(due.getDate()).padStart(2, '0')}-${String(due.getMonth() + 1).padStart(2, '0')}-${due.getFullYear()}`;
  }, [effectiveCreditDays, date]);

  // Memoized available groups list combining standard groups and masters groups
  const allAvailableGroups = useMemo(() => {
    const list = [...DEFAULT_BILL_GROUPS];
    [...MASTER_GROUPS, ...(masters?.groups || [])].forEach((g) => {
      if (g && !list.some((x) => x.toLowerCase() === g.toLowerCase())) {
        list.push(g);
      }
    });
    return list;
  }, [masters?.groups]);

  const createBillMutation = useMutation({
    mutationFn: async (allowDuplicate: boolean = false) => {
      const numAmount = parseFloat(amount);
      const key = selectedCompany + '|' + billFiles.map((f) => f.name + f.size).join(',');
      if (billFiles.length && uploadedIds.current?.key !== key) {
        uploadedIds.current = { key, ids: await uploadFiles(selectedCompany, billFiles) };
      }
      return api.post('/bills', {
        allow_duplicate: allowDuplicate,
        attachment_ids: billFiles.length ? uploadedIds.current?.ids ?? [] : [],
        company: selectedCompany,
        vendor: vendor.trim(),
        ...(knownVendor || !cleanGstin(newGstin) ? {} : { party_gstin: cleanGstin(newGstin) }),
        ref: ref.trim(),
        ...(ref.trim() ? {} : { no_number: true }),
        item: (multi ? lines[0].item : item).trim() || 'Goods/Services',
        group: multi ? lines[0].group : group,
        amount: numAmount,
        ...(multi ? { lines: toPayload(lines, linesIncluded) } : {}),
        date,
        ...(creditDays.trim() !== '' ? { credit_days: parseInt(creditDays, 10) } : {}),
        gst_amount: parseFloat(gst) || 0,
        ...((parseFloat(gst) || 0) > 0 ? { gst_kind: gstKind } : {}),
        ...(tdsOn ? { tds: tdsState.choice } : {}),
      }, { timeout: 180000 });   // a big Tally can take long to save: giving up early would call a saved bill "failed"
    },
    onSuccess: (res) => {
      const queued = !!res.data?.queued;
      setSavedBillInfo({
        vendor: vendor.trim(),
        ref: res.data?.ref || ref.trim(),
        item: (multi ? lines.map((l) => l.item.trim()).filter(Boolean).join(', ') : item.trim()) || 'Goods/Services',
        group: multi ? (lines[0]?.group || 'Fixed Assets') : group,
        amount: parseFloat(amount),
        company: selectedCompany,
        queued,
        tag: res.data?.pending_id ? `TF-${res.data.pending_id}` : undefined,
        vchNo: res.data?.voucher_no,
        vchType: res.data?.vch_type,
        tallyId: res.data?.tally_id,
        folder: res.data?.folder,
        tds: res.data?.tds ?? null,
      });
      queryClient.invalidateQueries({ queryKey: ['unpaid_bills'] });
      queryClient.invalidateQueries({ queryKey: ['pending-summary'] });
      queryClient.invalidateQueries({ queryKey: ['pending'] });
      queryClient.invalidateQueries({ queryKey: ['masters'] });
      refreshAttachments();
      setBillFiles([]);
      uploadedIds.current = null;
      // Reset form
      setVendor('');
      setRef('');
      setItem('');
      setGroup('Fixed Assets');
      setAmount('');
      setDate(todayStr);
      setCreditDays('');
      setGstRate('');
      setGstCustom('');
      setMulti(false);
      setLines([emptyLine(), emptyLine()]);
      setLinesIncluded(false);
      setSupplierPan('');
      setNewGstin('');
      setTdsState({ ready: false, choice: null, decision: null });
      setTdsPanelKey((k) => k + 1);
      setTouched({ vendor: false, ref: false, item: false, group: false, amount: false });
      if (queued) success('Saved, waiting for Tally', 'Tally Prime is offline. The bill will be posted when it is back (see Pending).');
      else success('Bill Recorded', `Successfully saved bill to ${selectedCompany}!`);
    },
    onError: (err: any) => {
      const detail = err.response?.data?.detail;
      if (detail && typeof detail === 'object' && detail.code === 'duplicate_bill') {
        setDuplicateInfo(detail.message);
        return;
      }
      const msg = (typeof detail === 'object' ? detail?.message : detail) || 'Failed to post bill to Tally Prime.';
      error('Posting Failed', msg);
    },
  });

  // Where "Deduct TDS?" starts: the supplier's own choice, else the company's (looked up once the name has settled)
  const [vendorSettled, setVendorSettled] = useState('');
  useEffect(() => { const t = setTimeout(() => setVendorSettled(vendor.trim()), 400); return () => clearTimeout(t); }, [vendor]);
  const supplierDefault = useQuery<{ default: 'ask' | 'yes' | 'no'; source: string; deducted_this_year: number }>({
    queryKey: ['tds-supplier-default', selectedCompany, vendorSettled],
    queryFn: async () => (await api.get('/tds/supplier-default', { params: { company: selectedCompany, supplier: vendorSettled } })).data,
    enabled: tdsOn && !!selectedCompany && !!vendorSettled,
    staleTime: 0,
    retry: false,
  });
  const tdsStart: 'ask' | 'yes' | 'no' = supplierDefault.data?.default ?? tdsSettings.data?.default_choice ?? 'ask';
  const newSupplier = tdsOn && !!vendor.trim() && !!masters && !(masters.vendors || []).some((v) => v.toLowerCase() === vendor.trim().toLowerCase());
  const panCheck = checkPan(supplierPan);
  const knownVendor = (masters?.vendors || []).find((v) => v.toLowerCase() === vendor.trim().toLowerCase()) || '';
  const vendorGstin = knownVendor ? gstinOf(masters?.gstin, knownVendor) : gstinProblem(newGstin) ? '' : cleanGstin(newGstin);
  // Save a valid PAN for a new supplier as soon as it is typed, so the TDS shown below uses it.
  useEffect(() => {
    if (!newSupplier || panCheck.status !== 'valid' || !selectedCompany) return;
    const t = setTimeout(() => {
      api.put('/tds/suppliers', { company: selectedCompany, supplier: vendor.trim(), pan: supplierPan, deductee_type: panCheck.deducteeType || null })
        .then(() => setPanTick((n) => n + 1)).catch(() => { /* the bill can still be posted; the PAN can be added under Supplier PAN */ });
    }, 500);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [supplierPan, newSupplier, vendor, selectedCompany]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setTouched({ vendor: true, ref: true, item: true, group: true, amount: true });

    if (!selectedCompany) {
      error('Company Required', 'Please select a target company.');
      return;
    }
    if (!vendor.trim()) {
      error('Supplier Required', 'Please enter a Supplier / Vendor Name.');
      return;
    }
    if (creditDays.trim() !== '' && parseInt(creditDays, 10) > 365) {
      error('Credit days', 'Credit days can be 0 to 365.');
      return;
    }
    if (!ref.trim() && (parseFloat(gst) || 0) > 0) {
      error('Bill number needed', 'A bill with GST needs the supplier\'s bill number (it is needed to claim the GST). Type the number, or remove the GST.');
      return;
    }
    if (multi && linesProblem(lines, linesIncluded)) {
      error('Lines of the bill', linesProblem(lines, linesIncluded));
      return;
    }
    if (!multi && item.trim() && item.trim().length < 2) {
      error('Item', 'Product / Item must be at least 2 characters, or leave it empty.');
      return;
    }
    if (!group.trim()) {
      error('Group Required', 'Tally Group is required.');
      return;
    }
    const numAmt = parseFloat(amount);
    if (isNaN(numAmt) || numAmt <= 0) {
      error('Invalid Amount', 'Please enter a valid bill amount greater than ₹0.');
      return;
    }
    if (!multi && gstRate === 'custom') {
      const r = parseFloat(gstCustom);
      if (!(r > 0 && r <= 100)) {
        error('GST (%)', 'Type a custom GST rate between 0 and 100%, or pick No GST.');
        return;
      }
    }
    if (!multi && gstOver !== null && gstDiffers(gstOver, autoGst)) {
      error('GST', gstDiffers(gstOver, autoGst));
      return;
    }
    const g = parseFloat(gst) || 0;
    if (g < 0 || g >= numAmt) {
      error('GST', 'GST must be less than the bill amount.');
      return;
    }
    if (!knownVendor && gstinProblem(newGstin)) {
      error('Check the GST number', gstinProblem(newGstin));
      return;
    }
    if (tdsOn) {
      if (newSupplier && supplierPan && panCheck.status === 'invalid') {
        error('PAN', panCheck.message);
        return;
      }
      if (!tdsState.ready) {
        error('TDS', 'Choose TDS for this bill: deduct under a section, exempt, or not applicable.');
        return;
      }
    }

    if (!ref.trim() && !window.confirm(`There is NO BILL NUMBER for this bill.\n\nTallyFlow will give it a reference starting with NB-. Save it?`)) return;
    createBillMutation.mutate(false);
  };

  const parsedAmount = parseFloat(amount) || 0;
  // What the voucher will really contain (TDS is credited to its own ledger)
  const dec = tdsOn && tdsState.ready ? tdsState.decision : null;
  const tdsAmt = dec && dec.outcome === 'DEDUCTED' ? dec.tds_amount : 0;
  const gstAmt = parseFloat(gst) || 0;
  const supplierAmt = parsedAmount - tdsAmt;
  // GST shown as CGST + SGST or IGST; the two halves always add up to the GST
  const gstSplit: [string, number][] = gstAmt <= 0 ? [] : gstKind === 'inter' ? [['IGST', gstAmt]]
    : [['CGST', splitGst(gstAmt)[0]], ['SGST', splitGst(gstAmt)[1]]];
  const inr = (n: number) => `₹${(Math.round(n * 100) / 100).toLocaleString('en-IN', { minimumFractionDigits: 2 })}`;

  return (
    <div className="w-full space-y-3">
      <PageHeader compact icon={FilePlus2} title="Add a Bill" subtitle="Enter a supplier bill or expense. It is posted straight into Tally Prime."
        actions={<>
          <label className="flex items-center gap-1.5 text-2xs font-bold uppercase tracking-wider text-text-muted">
            <Building2 className="w-4 h-4 text-primary" /> Company *
            <select value={selectedCompany} onChange={(e) => setSelectedCompany(e.target.value)} aria-label="Company"
              className="bg-background border border-border text-text font-bold text-xs rounded-md px-2.5 py-1.5 normal-case tracking-normal focus:outline-none focus:border-primary cursor-pointer">
              {companies.length === 0 && <option value="">No company open in Tally Prime</option>}
              <CompanyOptions companies={companies} />
            </select>
          </label>
          <Link to="/import" className="px-2.5 py-1.5 text-2xs font-bold text-text-muted hover:text-text border border-border rounded-lg">Import from Excel</Link>
          <button type="button" onClick={() => setIsCreateCompanyOpen(true)} title="Create a new company in Tally Prime"
            className="flex items-center gap-1 px-2.5 py-1.5 text-2xs font-bold text-primary bg-primary/10 hover:bg-primary/20 border border-primary/30 rounded-lg transition">
            <Plus className="w-3 h-3" /><span>New Company</span>
          </button>
        </>} />

      <OfflineNotice asOf={masters?.as_of} what="Bills" />

      {/* One card for the whole bill, top to bottom (supplier, item, amount, GST / TDS, file, Save); the preview beside it */}
      <div className="grid grid-cols-1 gap-4 w-full items-start xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <form onSubmit={handleSubmit} noValidate className="bg-surface border border-border rounded-xl shadow-xs p-4 space-y-3 min-w-0">
              <div className="grid grid-cols-1 sm:grid-cols-12 gap-3">
              {/* Supplier / Vendor Name */}
              <div className="sm:col-span-4">
                <SimpleAutocomplete
                  label="Supplier / Vendor Name"
                  value={vendor}
                  onChange={(val) => setVendor(val)}
                  options={masters?.vendors || []}
                  placeholder="Type or select supplier name (e.g. Arun, Blue Star, Pravin)"
                  icon={<User className="w-4 h-4" />}
                  required
                />
                {masters && <PartyGstin company={selectedCompany} party={knownVendor || vendor.trim()} exists={!!knownVendor} saved={vendorGstin}
                  value={newGstin} onChange={setNewGstin} onSaved={() => queryClient.invalidateQueries({ queryKey: ['masters'] })} />}
                {touched.vendor && !vendor.trim() && (
                  <p className="text-2xs text-error flex items-center gap-1 mt-1">
                    <AlertCircle className="w-3 h-3" /> Supplier / Vendor Name is required.
                  </p>
                )}
              </div>

              {/* Row: Invoice Ref & Bill Date */}
              <div className="contents">
                {/* Bill / Invoice Number (MANDATORY) */}
                <div className="sm:col-span-4">
                  <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1 whitespace-nowrap">
                    Bill number <span className="normal-case font-semibold">(optional)</span>
                  </label>
                  <div className="relative">
                    <Hash className="w-3.5 h-3.5 text-text-muted absolute left-2.5 top-3 pointer-events-none" />
                    <input
                      type="text"
                      value={ref}
                      onChange={(e) => setRef(e.target.value)}
                      onBlur={() => setTouched((p) => ({ ...p, ref: true }))}
                      placeholder="e.g. INV-2026-001"
                      data-field="bill-ref"
                      className={`w-full bg-background border text-text text-xs rounded py-2.5 pl-8 pr-3 focus:outline-none transition-colors ${
                        touched.ref && !ref.trim() && (parseFloat(gst) || 0) > 0
                          ? 'border-error focus:border-error'
                          : 'border-border focus:border-primary'
                      }`}
                    />
                  </div>
                  {!ref.trim() ? (
                    <span className={`text-2xs font-semibold mt-1 block ${(parseFloat(gst) || 0) > 0 ? 'text-error' : 'text-warn'}`} role="alert" data-testid="no-bill-number">
                      {(parseFloat(gst) || 0) > 0 ? 'A bill with GST needs the bill number.' : 'No bill number: an NB- number will be given.'}
                    </span>
                  ) : null}
                </div>

                {/* Bill Date with Calendar Picker on Click */}
                <div className="sm:col-span-4">
                  <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                    Bill Date <span className="text-error">*</span>
                  </label>
                  <div
                    className="relative cursor-pointer"
                    onClick={(e) => {
                      const input = e.currentTarget.querySelector('input');
                      try {
                        input?.showPicker();
                      } catch {
                        input?.focus();
                      }
                    }}
                  >
                    <Calendar className="w-3.5 h-3.5 text-primary absolute left-2.5 top-3 pointer-events-none" />
                    <input
                      type="date"
                      required
                      value={date}
                      onChange={(e) => setDate(e.target.value)}
                      onClick={(e) => {
                        try {
                          e.currentTarget.showPicker();
                        } catch {
                          // Fallback
                        }
                      }}
                      className="w-full bg-background border border-border text-text text-xs rounded py-2.5 pl-8 pr-3 focus:outline-none focus:border-primary transition-colors cursor-pointer"
                      title="Click anywhere to open calendar"
                    />
                  </div>
                </div>
              </div>

              </div>

              <div className="flex items-center justify-between gap-2 -mb-1">
                <span className="text-2xs uppercase tracking-wider text-text-muted font-bold">{multi ? 'Lines of the bill' : 'What was bought'}</span>
                <button type="button" onClick={() => setMulti((m) => !m)} aria-pressed={multi}
                  className="text-2xs font-bold text-primary hover:underline">
                  {multi ? 'Back to one item' : '+ Several items or GST rates'}</button>
              </div>
              {multi && <BillLines lines={lines} onChange={setLines} items={masters?.items || []} groups={allAvailableGroups}
                included={linesIncluded} onIncluded={setLinesIncluded} gstKind={gstKind} onGstKind={setGstKind} />}

              {/* Row: Product / Item & Tally Group */}
              {!multi && <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                {/* Product / Item */}
                <div>
                  <SimpleAutocomplete
                    label="Product / Item (optional)"
                    value={item}
                    onChange={(val) => setItem(val)}
                    options={masters?.items || []}
                    placeholder="e.g. Laptop, Split AC, Office Furniture"
                    icon={<Package className="w-4 h-4" />}
                  />
                  {touched.item && item.trim().length === 1 && (
                    <p className="text-2xs text-error flex items-center gap-1 mt-1">
                      <AlertCircle className="w-3 h-3" /> Product / Item must be at least 2 characters.
                    </p>
                  )}
                </div>

                {/* Tally Group Autocomplete */}
                <div>
                  <div className="space-y-1">
                    <label htmlFor="bill-group" className="block text-2xs uppercase tracking-wider text-text-muted font-bold">
                      Tally Group <span className="text-error">*</span>
                    </label>
                    <TypeOrPick id="bill-group" value={group} onChange={setGroup} options={allAvailableGroups} required
                      placeholder="e.g. Fixed Assets, Indirect Expenses"
                      className="w-full bg-background border border-border text-text text-xs rounded py-2.5 px-3 focus:outline-none focus:border-primary" />
                    {group.trim() && !allAvailableGroups.some((g) => g.toLowerCase() === group.trim().toLowerCase()) && (
                      <p className="text-2xs text-primary font-medium">New group (will be created in Tally)</p>
                    )}
                  </div>
                  {touched.group && !group.trim() && (
                    <p className="text-2xs text-error flex items-center gap-1 mt-1">
                      <AlertCircle className="w-3 h-3" /> Tally Group is required.
                    </p>
                  )}
                </div>
              </div>}

              {/* Bill Amount + Credit days */}
              <div className="grid grid-cols-1 sm:grid-cols-[2fr_1fr] gap-4">
              {multi ? (
                <div>
                  <span className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">Bill total (₹)</span>
                  <div className="w-full bg-surface-raised border border-border text-text text-xs font-mono font-bold rounded py-2.5 px-3" data-testid="multi-total">{amount || '0.00'}</div>
                  <span className="text-2xs text-text-muted mt-1 block">Worked out from the lines. Check it matches the bill.</span>
                </div>
              ) : (
              <div>
                <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                  Bill Amount (₹) <span className="text-error">*</span>
                </label>
                <input
                  type="number"
                  step="0.01"
                  min="0.01"
                  required
                  value={amountTyped}
                  onChange={(e) => setAmount(e.target.value)}
                  onBlur={() => setTouched((p) => ({ ...p, amount: true }))}
                  placeholder="0.00"
                  className={`w-full bg-background border text-text text-xs font-mono font-bold rounded py-2.5 px-3 focus:outline-none transition-colors ${
                    touched.amount && (!amountTyped || parseFloat(amountTyped) <= 0)
                      ? 'border-error focus:border-error'
                      : 'border-border focus:border-primary'
                  }`}
                />
                <span className="text-2xs text-text-muted mt-1 block">
                  {gstExtra && gstPct > 0 ? 'Amount before GST (the GST is added on top).' : 'Total amount on the bill.'}
                </span>
              </div>)}
              <div>
                <label htmlFor="credit-days" className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                  Credit days
                </label>
                <input
                  id="credit-days"
                  type="number"
                  min="0"
                  max="365"
                  step="1"
                  value={creditDays}
                  onChange={(e) => setCreditDays(e.target.value.replace(/[^0-9]/g, '').slice(0, 3))}
                  placeholder={defaultCreditDays != null ? String(defaultCreditDays) : '30'}
                  className={`w-full bg-background border text-text text-xs font-mono font-bold rounded py-2.5 px-3 focus:outline-none transition-colors ${
                    creditDays && parseInt(creditDays, 10) > 365 ? 'border-error' : 'border-border focus:border-primary'
                  }`}
                />
                <span className="text-2xs text-text-muted mt-1 block" data-testid="due-date">
                  {dueDateLabel ? `Due ${dueDateLabel}` : 'Due date = bill date + days'}
                  {creditDays.trim() === '' && defaultCreditDays != null ? ' (default)' : ''}
                </span>
              </div>
              </div>

              {/* GST for every company, and TDS for companies that use it (several lines: their GST is chosen above the lines) */}
              {(!multi || newSupplier || tdsOn) && <div className="border-t border-border pt-3 space-y-2" data-testid="gst-tds-column">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 items-start">
                  {newSupplier && (
                    <div>
                      <label htmlFor="supplier-pan" className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                        PAN of the new supplier
                      </label>
                      <input
                        id="supplier-pan"
                        value={supplierPan}
                        maxLength={10}
                        onChange={(e) => setSupplierPan(normalizePan(e.target.value).slice(0, 10))}
                        placeholder="AAAAA9999A"
                        className={`w-full bg-background border text-text text-xs font-mono font-bold tracking-wider rounded py-2.5 px-3 focus:outline-none ${panCheck.status === 'invalid' ? 'border-error' : 'border-border focus:border-primary'}`}
                      />
                      <span className={`text-2xs mt-1 block ${panCheck.status === 'invalid' ? 'text-error' : 'text-text-muted'}`}>
                        {supplierPan ? panCheck.message : 'Without a PAN, TDS is deducted at the higher rate.'}
                      </span>
                    </div>
                  )}
                  {!multi && <div>
                    <label htmlFor="bill-gst" className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                      GST (%)
                    </label>
                    <div className="flex flex-wrap gap-2">
                      <select
                        id="bill-gst"
                        value={gstRate}
                        onChange={(e) => setGstRate(e.target.value)}
                        className="flex-1 bg-background border border-border text-text text-xs font-bold rounded py-2.5 px-3 focus:outline-none focus:border-primary"
                      >
                        <option value="">No GST</option>
                        {['5', '12', '18', '28'].map((r) => <option key={r} value={r}>{r}%</option>)}
                        <option value="custom">Other rate...</option>
                      </select>
                      {gstRate === 'custom' && (
                        <input type="number" min="0" max="100" step="0.01" aria-label="Custom GST rate" value={gstCustom}
                          onChange={(e) => setGstCustom(e.target.value)} placeholder="%"
                          className="w-20 bg-background border border-border text-text text-xs font-mono font-bold rounded py-2.5 px-2 focus:outline-none focus:border-primary" />
                      )}
                    {gstPct > 0 && (
                      <div className="flex rounded-lg border border-border overflow-hidden text-2xs font-bold whitespace-nowrap" role="radiogroup" aria-label="GST is">
                        {([[false, 'Included', 'GST is included'], [true, 'Extra', 'GST is extra']] as [boolean, string, string][]).map(([v, text, full]) => (
                          <button key={text} type="button" role="radio" aria-label={full} title={full} aria-checked={gstExtra === v} onClick={() => setGstExtra(v)}
                            className={`flex-1 px-2 py-1.5 ${gstExtra === v ? 'bg-primary text-white' : 'text-text-muted hover:text-text hover:bg-surface-raised'}`}>{text}</button>
                        ))}
                      </div>
                    )}
                    </div>
                    {gstPct > 0 && (
                      <div className="flex rounded-lg border border-border overflow-hidden text-2xs font-bold mt-2 w-full" role="radiogroup" aria-label="GST type">
                        {([['intra', 'Same state: CGST + SGST'], ['inter', 'Other state: IGST']] as ['intra' | 'inter', string][]).map(([k, text]) => (
                          <button key={k} type="button" role="radio" aria-checked={gstKind === k} onClick={() => setGstKind(k)}
                            className={`flex-1 min-w-0 px-2 py-1.5 text-center leading-tight ${gstKind === k ? 'bg-primary text-white' : 'text-text-muted hover:text-text hover:bg-surface-raised'}`}>{text}</button>
                        ))}
                      </div>
                    )}
                    {gstPct > 0 && typedNum > 0 && (
                      <div className="mt-2"><GstBoxes key={gstKind} kind={gstKind} gst={singleGst} onType={setGstOver} /></div>
                    )}
                    <span className="text-2xs text-text-muted mt-1 block" data-testid="gst-help">
                      {!gst ? (tdsOn ? 'Pick the rate if the bill shows GST. TDS is worked out before GST.' : 'Pick the rate if the bill shows GST.')
                        : extraOn ? `GST ₹${gst} on top: bill total ₹${parseFloat(amount).toFixed(2)}${tdsOn ? `; TDS on ₹${typedNum.toFixed(2)}` : ''}.`
                          : `GST ₹${gst} inside the amount${tdsOn ? `; TDS on ₹${money2(parseFloat(amount) - parseFloat(gst)).toFixed(2)}` : ''}.`}
                    </span>
                  </div>}
                  </div>
                  {tdsOn && <TdsPanel
                    key={tdsPanelKey}
                    company={selectedCompany}
                    supplier={vendor}
                    date={date}
                    amount={parseFloat(amount) || 0}
                    gst={parseFloat(gst) || 0}
                    refreshKey={panTick}
                    defaultChoice={tdsStart}
                    deductedThisYear={supplierDefault.data?.deducted_this_year ?? 0}
                    onChange={setTdsState}
                  />}
              </div>}

              {/* Bill image / PDF (optional) */}
              <AttachmentPicker
                label="Bill image or PDF"
                hint="JPG, PNG or PDF, up to 10 MB each. Drag files here."
                files={billFiles}
                onChange={setBillFiles}
                disabled={createBillMutation.isPending}
              />

              {/* Submit CTA */}
              <div className="pt-3 border-t border-border flex justify-end">
                <button
                  type="submit"
                  disabled={createBillMutation.isPending}
                  className="w-full sm:w-auto bg-primary hover:bg-primary-hover text-white font-bold text-xs px-7 py-3 rounded-lg shadow-sm hover:shadow transition-all flex items-center justify-center gap-2 disabled:opacity-50 cursor-pointer"
                >
                  <FilePlus2 className="w-4 h-4" />
                  <span>
                    {createBillMutation.isPending
                      ? `Posting to ${selectedCompany}...`
                      : `Save Bill to ${selectedCompany} in Tally Prime`}
                  </span>
                </button>
              </div>
        </form>

        {/* Right Column: Live Digital Voucher Preview & Recent Activity */}
        <div className="space-y-2 min-w-0">
          {/* Live Digital Voucher Preview Card */}
          <div className="bg-surface border border-border rounded-xl p-3 shadow-xs space-y-2">
            <div className="flex items-center justify-between pb-2 border-b border-border">
              <div className="flex items-center gap-2">
                <FileText className="w-4 h-4 text-primary" />
                <h3 className="font-bold text-xs uppercase tracking-wider text-text">
                  Preview
                </h3>
              </div>
              <span className="text-2xs font-mono uppercase bg-primary/10 text-primary px-2 py-0.5 rounded font-bold whitespace-nowrap">
                Purchase Vch
              </span>
            </div>

            {/* Voucher Body */}
            <div className="bg-surface-raised rounded-lg p-2.5 border border-border space-y-1.5">
              <div className="flex justify-between items-center text-xs">
                <span className="text-text-muted">Company:</span>
                <span className="font-bold text-text">{selectedCompany}</span>
              </div>
              {vendor.trim() && (
                <div className="flex justify-between items-center gap-3 text-xs" data-testid="preview-gstin">
                  <span className="text-text-muted">Supplier GST number:</span>
                  <span className={vendorGstin ? 'font-mono font-bold text-text' : 'text-text-muted'}>{vendorGstin || 'Not added'}</span>
                </div>
              )}
              <div className="flex justify-between items-center text-xs">
                <span className="text-text-muted">Voucher Date:</span>
                <span className="font-semibold text-text">{date || 'N/A'}</span>
              </div>
              <div className="flex justify-between items-center text-xs">
                <span className="text-text-muted">Invoice Ref #:</span>
                <span className="font-mono font-bold text-primary">
                  {ref || '—'}
                </span>
              </div>

              {/* Bill amount, GST, TDS and what is paid: top to bottom */}
              {parsedAmount > 0 && (
                <dl className="border-t border-border pt-3 space-y-1.5 text-xs" data-testid="preview-working">
                  {gstAmt > 0 && <div className="flex justify-between gap-3"><dt className="text-text-muted">Amount before GST</dt><dd className="font-mono">{inr(parsedAmount - gstAmt)}</dd></div>}
                  {gstAmt > 0 && gstSplit.map(([name, v]) => (
                    <div key={name} className="flex justify-between gap-3" data-testid={`preview-gst-${name.toLowerCase()}`}>
                      <dt className="text-text-muted">+ {name}{!multi && gstPct > 0 ? ` ${name === 'IGST' ? gstPct : gstPct / 2}%` : ''}</dt><dd className="font-mono">{inr(v)}</dd>
                    </div>
                  ))}
                  <div className={`flex justify-between gap-3 ${gstAmt > 0 ? 'border-t border-border pt-1.5' : ''}`}><dt className="font-semibold text-text">Bill total</dt><dd className="font-mono font-semibold">{inr(parsedAmount)}</dd></div>
                  {tdsOn && (dec ? (
                    <>
                      <div className="flex justify-between gap-3">
                        <dt className="text-text-muted">{tdsAmt > 0 ? `− TDS ${dec.rate}% on ${inr(dec.base_amount)}` : 'TDS'}</dt>
                        <dd className={`font-mono ${tdsAmt > 0 ? 'font-semibold text-text' : 'text-text-muted'}`}>
                          {tdsAmt > 0 ? inr(tdsAmt) : dec.outcome === 'BELOW_THRESHOLD' ? 'None: below the limit' : dec.outcome === 'EXEMPT' ? 'None: exempt' : 'None: not deducted'}
                        </dd>
                      </div>
                      {dec.pan && <div className="flex justify-between gap-3"><dt className="text-text-muted">Supplier PAN</dt><dd className="font-mono">{dec.pan}</dd></div>}
                    </>
                  ) : (
                    <div className="flex justify-between gap-3"><dt className="text-text-muted">TDS</dt><dd className="text-text-muted">{!vendor.trim() ? 'Choose the supplier first' : 'Finish the TDS choice on the left'}</dd></div>
                  ))}
                </dl>
              )}

              {/* What is paid to the supplier */}
              <div className="border-t border-border pt-3 flex justify-between items-baseline">
                <span className="text-xs uppercase font-bold text-text-muted">{tdsAmt > 0 ? 'You pay the supplier:' : 'Total payable:'}</span>
                <span className="text-lg font-mono font-bold text-success">{inr(supplierAmt)}</span>
              </div>

              <div className="border-t border-border pt-2 space-y-1.5 text-xs" data-testid="preview-entries">
                <div className="text-3xs uppercase tracking-wider font-bold text-text-muted">Entries made in Tally</div>
                {/* Debit Line(s): one per line of the bill */}
                {(multi ? lines.map((l) => [l.item.trim() || 'Item', l.group, lineParts(l, linesIncluded).base] as [string, string, number])
                  : [[item.trim() || 'Goods/Services', group, parsedAmount - gstAmt] as [string, string, number]]).map(([n, g, a], i) => (
                  <div key={i} className="flex justify-between items-center gap-3" data-testid="preview-entry-item">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="text-2xs font-bold text-primary bg-primary/10 px-1 rounded">Dr</span>
                      <span className="text-text font-medium truncate">{n}</span>
                      <span className="text-3xs text-primary font-bold bg-primary/10 px-1.5 py-0.2 rounded">
                        {g}
                      </span>
                    </div>
                    <span className="font-mono font-bold text-text">{inr(a)}</span>
                  </div>))}

                {/* Debit Lines: the GST paid on the purchase */}
                {gstSplit.map(([name, v]) => (
                  <div key={name} className="flex justify-between items-center gap-3" data-testid={`preview-entry-${name.toLowerCase()}`}>
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="text-2xs font-bold text-primary bg-primary/10 px-1 rounded">Dr</span>
                      <span className="text-text font-medium truncate">Input {name}</span>
                      <span className="text-3xs text-primary font-bold bg-primary/10 px-1.5 py-0.2 rounded">Duties &amp; Taxes</span>
                    </div>
                    <span className="font-mono font-bold text-text">{inr(v)}</span>
                  </div>
                ))}

                {/* Credit Line: supplier */}
                <div className="flex justify-between items-center gap-3">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className="text-2xs font-bold text-accent bg-accent/10 px-1 rounded">Cr</span>
                    <span className="text-text font-medium truncate">{vendor || 'Supplier / Vendor'}</span>
                    <span className="text-3xs text-accent font-bold bg-accent/10 px-1.5 py-0.2 rounded">
                      Sundry Creditors
                    </span>
                  </div>
                  <span className="font-mono font-bold text-text">{inr(supplierAmt)}</span>
                </div>

                {/* Credit Line: TDS Payable */}
                {tdsAmt > 0 && (
                  <div className="flex justify-between items-center gap-3" data-testid="preview-tds-line">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="text-2xs font-bold text-accent bg-accent/10 px-1 rounded">Cr</span>
                      <span className="text-text font-medium truncate">{tdsState.ledger || 'TDS Payable'}</span>
                      <span className="text-3xs text-accent font-bold bg-accent/10 px-1.5 py-0.2 rounded">Duties &amp; Taxes</span>
                    </div>
                    <span className="font-mono font-bold text-text">{inr(tdsAmt)}</span>
                  </div>
                )}
              </div>

            </div>
          </div>

          {/* Recent Bills in Company */}
          <div className={`bg-surface border border-border rounded-xl p-3 shadow-xs space-y-2`}>
            <div className="flex items-center justify-between pb-2 border-b border-border">
              <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-text">
                <Clock className="w-4 h-4 text-text-muted" />
                <span>Recent unpaid bills ({selectedCompany})</span>
              </div>
              <span className="text-2xs text-text-muted">
                {recentBillsData?.total || 0} total unpaid
              </span>
            </div>

            <div className="space-y-2">
              {recentBillsData?.items && recentBillsData.items.length > 0 ? (
                recentBillsData.items.slice(0, tdsOn ? 1 : 2).map((b) => (
                  <div
                    key={`${b.vendor}-${b.ref}`}
                    className="p-2.5 bg-surface-raised rounded-lg border border-border flex items-center justify-between text-xs"
                  >
                    <div>
                      <div className="font-bold text-text">{b.vendor}</div>
                      <div className="text-2xs text-text-muted flex items-center gap-1">
                        <span className="font-mono">#{b.ref}</span>
                        <span>&bull;</span>
                        <span>{b.item}</span>
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="font-mono font-bold text-text">
                        ₹{b.amount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                      </div>
                      <div className="text-2xs text-accent font-medium">Pending</div>
                    </div>
                  </div>
                ))
              ) : (
                <div className="py-6 text-center text-xs text-text-muted">
                  No unpaid bills found in {selectedCompany}.
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Centered Success Dialog */}
      {duplicateInfo && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" role="dialog" aria-modal="true" aria-label="Bill already in Tally">
          <div className="bg-surface border border-warn/40 rounded-xl shadow-2xl max-w-md w-full p-5 space-y-4">
            <h3 className="font-bold text-sm text-text flex items-center gap-2">
              <span className="text-warn">⚠</span> This bill is already in Tally
            </h3>
            <p className="text-xs text-text-muted">{duplicateInfo}</p>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                data-dialog-close
                autoFocus
                onClick={() => {
                  setDuplicateInfo(null);
                  window.setTimeout(() => (document.querySelector('[data-field="bill-ref"]') as HTMLInputElement | null)?.select(), 50);
                }}
                className="px-3 py-1.5 text-xs font-bold rounded bg-primary text-white hover:bg-primary-hover"
              >
                Change bill number
              </button>
              <button
                type="button"
                onClick={() => {
                  setDuplicateInfo(null);
                  createBillMutation.mutate(true);
                }}
                className="px-3 py-1.5 text-xs rounded border border-warn/40 text-warn hover:bg-warn/10"
              >
                Post anyway
              </button>
            </div>
          </div>
        </div>
      )}

      {savedBillInfo && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4" role="dialog" aria-modal="true">
          <div className="bg-surface border border-border rounded-xl shadow-2xl max-w-md w-full p-6 space-y-4 animate-in fade-in zoom-in-95 duration-150">
            <div className="flex items-center justify-between pb-3 border-b border-border">
              <div className={`flex items-center gap-2 ${savedBillInfo.queued ? 'text-warn' : 'text-success'}`}>
                <CheckCircle2 className="w-5 h-5" />
                <h3 className="font-bold text-sm text-text">
                  {savedBillInfo.queued ? 'Bill saved. Waiting for Tally' : 'Bill Successfully Posted!'}
                </h3>
              </div>
              <button
                data-dialog-close
                onClick={() => setSavedBillInfo(null)}
                className="text-text-muted hover:text-text p-1 transition-colors rounded cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {savedBillInfo.queued && (
              <p className="text-xs text-text-muted">
                Tally Prime is offline, so this bill is kept safely in TallyFlow ({savedBillInfo.tag}). It will be posted
                to Tally when it is back: use <strong className="text-text">Post all to Tally</strong> on the banner or the
                Pending screen.
              </p>
            )}
            <div className="p-4 bg-surface-raised rounded-lg border border-border space-y-2.5 text-xs">
              <div className="flex justify-between">
                <span className="text-text-muted">Company:</span>
                <span className="font-bold text-primary">{savedBillInfo.company}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-text-muted">Supplier / Vendor:</span>
                <span className="font-bold text-text">{savedBillInfo.vendor}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-text-muted">Bill / Invoice #:</span>
                <span className="font-mono text-primary font-bold">{savedBillInfo.ref}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-text-muted">Product / Item:</span>
                <span className="font-semibold text-text flex items-center gap-1.5">
                  <span>{savedBillInfo.item}</span>
                  <span className="text-3xs text-primary font-bold bg-primary/10 px-1.5 py-0.2 rounded">
                    {savedBillInfo.group || 'Fixed Assets'}
                  </span>
                </span>
              </div>
              <VoucherInfo vchType={savedBillInfo.vchType} vchNo={savedBillInfo.vchNo} tallyId={savedBillInfo.tallyId}/>
              {savedBillInfo.tds && (
                <div className="flex justify-between">
                  <span className="text-text-muted">TDS:</span>
                  <span className="font-semibold text-text text-right">
                    {savedBillInfo.tds.outcome === 'DEDUCTED'
                      ? `₹${savedBillInfo.tds.tds_amount.toLocaleString('en-IN', { minimumFractionDigits: 2 })} deducted; ₹${savedBillInfo.tds.net_payable.toLocaleString('en-IN', { minimumFractionDigits: 2 })} payable`
                      : savedBillInfo.tds.outcome === 'BELOW_THRESHOLD' ? 'None (below the limit)'
                      : savedBillInfo.tds.outcome === 'EXEMPT' ? 'None (exempt)' : 'None (not applicable)'}
                  </span>
                </div>
              )}
              <div className="flex justify-between border-t border-border pt-2">
                <span className="text-text-muted">Amount Recorded:</span>
                <span className="font-mono font-bold text-success text-base">
                  ₹{savedBillInfo.amount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                </span>
              </div>
            </div>

            <div className="flex justify-end pt-2">
              <button
                onClick={() => setSavedBillInfo(null)}
                className="px-6 py-2 bg-primary text-white text-xs font-bold rounded-lg shadow hover:bg-primary-hover transition-colors cursor-pointer"
              >
                Done
              </button>
            </div>
          </div>
        </div>
      )}
      {/* Create New Company Modal */}
      <CreateCompanyModal
        isOpen={isCreateCompanyOpen}
        onClose={() => setIsCreateCompanyOpen(false)}
      />
    </div>
  );
};
