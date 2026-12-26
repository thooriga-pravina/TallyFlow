import React, { useState, useEffect, useMemo, useRef } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  IndianRupee,
  CreditCard,
  Building2,
  Calendar,
  Layers,
  PlusCircle,
  CheckCircle2,
  X,
  Search,
  Check,
  ChevronDown,
  Sparkles,
  FileText,
  Clock,
  ArrowRight,
  ShieldCheck,
  Zap,
  GitCommit,
  Receipt,
  History,
  Landmark,
  Smartphone,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import { canAddBank } from '../utils/canAddBank';
import { OfflineNotice } from '../components/Pending/OfflineNotice';
import { AttachmentPicker } from '../components/Attachments/AttachmentPicker';
import { VoucherInfo } from '../components/Vouchers/VoucherInfo';
import { uploadFiles, useRefreshAttachments } from '../components/Attachments/attachments';
import api from '../services/api';
import { MastersData, PagedBillsResponse, BillItem } from '../types';
import { formatINR, formatDisplayDate } from '../utils/formatters';
import { focusSibling } from '../keyboard/keyboard';
import { CompanyOptions } from '../components/Common/CompanyOptions';
import { DirectEntryForm, NoBillTick } from '../components/Entry/DirectEntryForm';
import { PageHeader } from '../components/Common/PageHeader';
import { UnpaidBillPicker, TdsNote } from '../components/Payments/UnpaidBillPicker';
import { GroupTag, groupFor } from '../components/Common/GroupTag';

const PAYMENT_MODES = ['Cash', 'UPI', 'Bank Cheque', 'Net Banking (NEFT)'] as const;

/** The bill number as typed or copied, without words put in front of it on other screens:
 * "Bill MOS/26-27/112", "Bill No: 4245", "Bill #4245", "#4245" -> "MOS/26-27/112", "4245", ...
 * A number that really starts with letters ("INV-2026-001", "BILL-7") is kept: the word must be followed by a space, # or :. */
export function cleanBillRef(r: string): string {
  return (r || '').trim().replace(/^(bill|invoice|inv)(?=[\s#:.])\s*(no\.?(?![a-z])|number(?![a-z]))?\s*[#:.]?\s*/i, '').replace(/^#+/, '').trim();
}
/** For comparing bill numbers: cleaned, without spaces, any case ("MOS / 26-27 / 112" = "mos/26-27/112"). */
export function billRefKey(r: string): string {
  return cleanBillRef(r).replace(/\s+/g, '').toLowerCase();
}

export const PayBillPage: React.FC = () => {
  const [searchParams] = useSearchParams();
  const [direct, setDirect] = useState(false);            // money paid with no bill at all (a loan, rent, salary...)
  const queryClient = useQueryClient();
  const { selectedCompany, setSelectedCompany, user } = useAuth();
  const { success, error } = useToast();
  // Optional payment proof (non-cash only), uploaded once when the payment is saved
  const [proofFiles, setProofFiles] = useState<File[]>([]);
  const uploadedProof = useRef<{ key: string; ids: string[] } | null>(null);
  const refreshAttachments = useRefreshAttachments();
  // Cash rules: a refused payment (single limit) or the day notice waiting for confirmation
  const [cashBlock, setCashBlock] = useState<any | null>(null);
  const [noticeAccepted, setNoticeAccepted] = useState(false);

  const todayStr = new Date().toISOString().split('T')[0];

  // Helper to normalize invoice references for robust fuzzy matching (strips leading # and whitespace)
  const normalizeRef = billRefKey;

  // Form states
  const [selectedBillRef, setSelectedBillRef] = useState(
    searchParams.get('ref')?.replace(/^#+/, '').trim() || ''
  );
  const [billSearchInput, setBillSearchInput] = useState(
    searchParams.get('ref')?.replace(/^#+/, '').trim() || ''
  );
  const [vendor, setVendor] = useState(searchParams.get('vendor') || '');
  const [amount, setAmount] = useState(searchParams.get('amount') || '');
  const navigate = useNavigate();
  const backTo = searchParams.get('back') || '';           // opened from a bank line: back to that reconciliation after Done
  const [paymentMode, setPaymentMode] = useState<'Cash' | 'UPI' | 'Bank Cheque' | 'Net Banking (NEFT)'>(
    () => (['UPI', 'Bank Cheque', 'Net Banking (NEFT)'].includes(searchParams.get('mode') || '') ? searchParams.get('mode') : 'UPI') as 'UPI');
  const [bankAccount, setBankAccount] = useState('');   // a real bank of the company, chosen below once its banks are read
  const wantBank = useRef(searchParams.get('bank') || '');   // from bank reconciliation: chosen once the company's banks are read
  const [instrumentRef, setInstrumentRef] = useState(searchParams.get('utr') || '');   // from bank reconciliation
  const [paymentDate, setPaymentDate] = useState(() => (/^\d{4}-\d{2}-\d{2}$/.test(searchParams.get('date') || '') ? searchParams.get('date')! : todayStr));   // the day the bank paid
  const [chequeDate, setChequeDate] = useState(todayStr);

  // The supplier was chosen first: their unpaid bills are listed with tick boxes
  const [bySupplier, setBySupplier] = useState(false);
  // Two or more ticked bills, paid by one payment: bill number -> amount for that bill
  const [picks, setPicks] = useState<Record<string, string>>({});
  const pickedRefs = Object.keys(picks);
  const multi = pickedRefs.length > 1;

  // Auto-detection flag
  const [autoDetectedCompany, setAutoDetectedCompany] = useState<string | null>(null);

  // Bill dropdown suggestion open state
  const [isBillDropdownOpen, setIsBillDropdownOpen] = useState(false);
  const billDropdownRef = useRef<HTMLDivElement>(null);

  // React to URL search parameter changes (e.g. clicking 'Settle' from Unpaid Bills)
  useEffect(() => {
    const qRef = searchParams.get('ref');
    const qVendor = searchParams.get('vendor');
    const qAmount = searchParams.get('amount');
    const qCompany = searchParams.get('company');

    if (qRef) {
      const clean = qRef.trim().replace(/^#+/, '');
      setSelectedBillRef(clean);
      setBillSearchInput(clean);
    }
    if (qVendor) setVendor(qVendor);
    if (qAmount) setAmount(qAmount);
    if (qCompany) {
      setSelectedCompany(qCompany);
      setAutoDetectedCompany(qCompany);
    }
  }, [searchParams, setSelectedCompany]);

  // Add Bank Modal state
  const [isAddBankOpen, setIsAddBankOpen] = useState(false);
  const [newBankName, setNewBankName] = useState('');
  const [isAddingBank, setIsAddingBank] = useState(false);

  // Payment Success Dialog state
  const [paymentResult, setPaymentResult] = useState<{
    vendor: string;
    ref: string;
    amount: number;
    mode: string;
    clearedAmount: number;
    advanceAmount: number;
    company: string;
    voucherNo?: string;
    vchType?: string | null;
    tallyId?: string | null;
    folder?: string | null;
    queued?: boolean;
    message?: string;
  } | null>(null);

  // Close bill dropdown when clicking outside
  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (billDropdownRef.current && !billDropdownRef.current.contains(e.target as Node)) {
        setIsBillDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // URL query parameter for company
  const queryCompany = searchParams.get('company');
  useEffect(() => {
    if (queryCompany && queryCompany !== selectedCompany) {
      setSelectedCompany(queryCompany);
    }
  }, [queryCompany]);

  // Fetch loaded companies for selector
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

  // Fetch unpaid bills ACROSS ALL OPEN COMPANIES (No company filter = multi-company scan)
  const { data: allUnpaidData, isLoading: isBillsLoading } = useQuery<PagedBillsResponse>({
    queryKey: ['unpaid_bills', 'ALL_OPEN_COMPANIES'],
    queryFn: async () => {
      const res = await api.get<PagedBillsResponse>('/bills/unpaid?page=1&page_size=1000', { timeout: 120000 });
      return res.data;
    },
    staleTime: 15000,
  });
  // The chosen company on its own: much faster than every open company, so its suppliers and bills come first
  const { data: companyUnpaid, isLoading: isCompanyBillsLoading } = useQuery<PagedBillsResponse>({
    queryKey: ['unpaid_bills', selectedCompany],
    queryFn: async () =>
      (await api.get<PagedBillsResponse>(`/bills/unpaid?page=1&page_size=1000&company=${encodeURIComponent(selectedCompany)}`, { timeout: 120000 })).data,
    enabled: !!selectedCompany,
    staleTime: 15000,
  });
  const allBills = useMemo(() => {
    const every = allUnpaidData?.items || [];
    if (!companyUnpaid?.items) return every;
    return [...companyUnpaid.items.filter((b) => b.company === selectedCompany), ...every.filter((b) => b.company !== selectedCompany)];
  }, [allUnpaidData, companyUnpaid, selectedCompany]);

  // Fetch masters (banks) for selected company
  const { data: masters } = useQuery<MastersData>({
    queryKey: ['masters', selectedCompany],
    queryFn: async () => {
      const res = await api.get<MastersData>(`/masters?company=${encodeURIComponent(selectedCompany)}`);
      return res.data;
    },
    staleTime: 20000,
  });
  // The Payment voucher number Tally is expected to give (its automatic numbering; the final one comes back after posting)
  const { data: nextVch } = useQuery<{ next: string | null }>({
    queryKey: ['next-vch', 'Payment', selectedCompany, paymentDate],
    queryFn: async () => (await api.get('/payments/next-number', { params: { company: selectedCompany, date: paymentDate || undefined } })).data,
    enabled: !!selectedCompany,
    staleTime: 10000,
    retry: false,
  });
  // Only the banks that exist in this company's Tally (never a made-up list); a new one is added with "Add Bank".
  const addedBank = useRef('');   // a bank just created with "Add Bank" (kept while the list reloads)
  const realBanks = useMemo(() => {
    const list = masters?.bank_ledgers ?? masters?.banks ?? [];
    return addedBank.current && !list.includes(addedBank.current) ? [...list, addedBank.current] : list;
  }, [masters]);
  useEffect(() => { addedBank.current = ''; setBankAccount(''); }, [selectedCompany]);   // another company: its own bank is chosen again
  useEffect(() => {
    if (!masters || (bankAccount && (realBanks.includes(bankAccount) || bankAccount === addedBank.current))) return;
    setBankAccount(wantBank.current && realBanks.includes(wantBank.current) ? wantBank.current : realBanks.length === 1 ? realBanks[0] : '');
  }, [masters, realBanks, bankAccount]);

  // Filter bills matching the typed bill search input
  const matchingBills = useMemo(() => {
    const q = normalizeRef(billSearchInput);
    if (!q) return allBills.slice(0, 10);
    return allBills.filter(
      (b) =>
        normalizeRef(b.ref).includes(q) ||
        b.vendor.toLowerCase().includes(q) ||
        (b.company && b.company.toLowerCase().includes(q))
    );
  }, [allBills, billSearchInput]);

  // Keyboard for the bill list: rows 1..n = the unpaid bills (row 0 is only a note: advance payments are not allowed).
  const [billHighlight, setBillHighlight] = useState(-1);
  const billListRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    setBillHighlight(billSearchInput.trim() && matchingBills.length ? 1 : -1);
  }, [billSearchInput, isBillDropdownOpen]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    billListRef.current?.querySelector(`[data-bidx="${billHighlight}"]`)?.scrollIntoView({ block: 'nearest' });
  }, [billHighlight]);

  const handleBillKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    const last = matchingBills.length; // highest row index
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!isBillDropdownOpen) {
        setIsBillDropdownOpen(true);
        return;
      }
      if (last < 1) return;
      setBillHighlight((h) => (e.key === 'ArrowDown' ? (h >= last ? 1 : Math.max(h + 1, 1)) : h <= 1 ? last : h - 1));
    } else if (e.key === 'Enter' && !e.shiftKey && isBillDropdownOpen) {
      e.preventDefault();
      if (billHighlight > 0 && matchingBills[billHighlight - 1]) handleSelectBill(matchingBills[billHighlight - 1]);
      else setIsBillDropdownOpen(false); // keep what was typed
      const input = e.currentTarget;
      window.setTimeout(() => focusSibling(input, 1), 0);
    } else if (e.key === 'Escape' && isBillDropdownOpen) {
      e.preventDefault();
      setIsBillDropdownOpen(false);
    } else if (e.key === 'Tab') {
      setIsBillDropdownOpen(false);
    }
  };

  // Exact matched bill
  const matchedBill = useMemo<BillItem | undefined>(() => {
    const q = normalizeRef(selectedBillRef || billSearchInput);
    if (!q) return undefined;
    const same = allBills.filter((b) => normalizeRef(b.ref) === q);
    return same.find((b) => b.vendor === vendor && b.company === selectedCompany) ?? same[0];
  }, [selectedBillRef, billSearchInput, allBills, vendor, selectedCompany]);

  // When matchedBill is found (upon typing, allBills load, or settle click), auto-fill vendor, amount, company!
  useEffect(() => {
    if (matchedBill) {
      if (!vendor || vendor !== matchedBill.vendor) {
        setVendor(matchedBill.vendor);
      }
      if (!amount || parseFloat(amount) === 0) {
        setAmount(matchedBill.amount.toString());
      }
      if (matchedBill.company && matchedBill.company !== selectedCompany) {
        setSelectedCompany(matchedBill.company);
        setAutoDetectedCompany(matchedBill.company);
      } else if (matchedBill.company) {
        setAutoDetectedCompany(matchedBill.company);
      }
    }
  }, [matchedBill]);

  const supplierNames = useMemo(
    () => Array.from(new Set(allBills.filter((b) => b.company === selectedCompany).map((b) => b.vendor))).sort((a, b) => a.localeCompare(b)),
    [allBills, selectedCompany],
  );
  const supplierBills = useMemo(() => {
    const v = vendor.trim().toLowerCase();
    return v ? allBills.filter((b) => b.company === selectedCompany && b.vendor.toLowerCase() === v) : [];
  }, [allBills, vendor, selectedCompany]);
  const showPicker = supplierBills.length > (bySupplier ? 0 : 1);

  // What is ticked in the list: several bills, or the one chosen bill
  const ticked: Record<string, string> = multi ? picks
    : matchedBill && supplierBills.some((b) => b.ref === matchedBill.ref) ? { [matchedBill.ref]: amount } : {};
  const totalOf = (m: Record<string, string>) =>
    String(Object.values(m).reduce((sum, v) => sum + Math.round((parseFloat(v) || 0) * 100), 0) / 100);

  const applyPicks = (next: Record<string, string>) => {
    const refs = Object.keys(next);
    const one = refs.length === 1 ? refs[0] : '';
    setPicks(refs.length > 1 ? next : {});
    setSelectedBillRef(one);
    setBillSearchInput(one);
    setAmount(refs.length > 1 ? totalOf(next) : one ? next[one] : '');
  };
  const toggleBill = (b: BillItem) => {
    const next = { ...ticked };
    if (b.ref in next) delete next[b.ref];
    else next[b.ref] = String(b.amount);
    applyPicks(next);
  };
  const changePickAmount = (ref: string, value: string) => {
    if (multi) applyPicks({ ...picks, [ref]: value });
    else setAmount(value);
  };
  // The supplier typed or picked first: any bill chosen for another name is dropped
  const handleSupplierChange = (value: string) => {
    const known = supplierNames.find((n) => n.toLowerCase() === value.trim().toLowerCase());
    setVendor(known ?? value);
    setBySupplier(true);
    applyPicks({});
  };
  useEffect(() => { setPicks({}); }, [selectedCompany]);
  useEffect(() => { if (searchParams.get('ref')) { setPicks({}); setBySupplier(false); } }, [searchParams]);

  // Function to select and auto-fill a bill
  const handleSelectBill = (b: BillItem) => {
    setPicks({});
    setBySupplier(false);
    const cleanRef = b.ref.replace(/^#+/, '').trim();
    setSelectedBillRef(cleanRef);
    setBillSearchInput(cleanRef);
    setVendor(b.vendor);
    setAmount(b.amount.toString());
    setIsBillDropdownOpen(false);

    // Auto-detect and switch target company!
    if (b.company && b.company !== selectedCompany) {
      setSelectedCompany(b.company);
      setAutoDetectedCompany(b.company);
      success('Company Auto-Detected', `Switched target company to '${b.company}' for Bill #${cleanRef}.`);
    } else {
      setAutoDetectedCompany(b.company || selectedCompany);
    }
  };

  // Function when user types directly into bill number box
  const handleBillInputChange = (val: string) => {
    setPicks({});
    setBySupplier(false);
    setBillSearchInput(val);
    setIsBillDropdownOpen(true);

    const norm = normalizeRef(val);
    if (!norm) {
      setSelectedBillRef('');
      setAutoDetectedCompany(null);
      return;
    }

    // Check if what they typed matches an unpaid bill ref
    const exactMatch = allBills.find(
      (b) => normalizeRef(b.ref) === norm
    );
    if (exactMatch) {
      handleSelectBill(exactMatch);
    } else {
      // Keep typed bill ref active so payment is disbursed against this invoice number
      setSelectedBillRef(cleanBillRef(val));
    }
  };

  // Clear bill selection
  const handleClearBill = () => {
    setPicks({});
    setBySupplier(false);
    setSelectedBillRef('');
    setBillSearchInput('');
    setVendor('');
    setAmount('');
    setInstrumentRef('');
    setChequeDate(paymentDate || todayStr);
    setAutoDetectedCompany(null);
    setIsBillDropdownOpen(false);
  };

  // Live Smart Split calculations
  const splitPreview = useMemo(() => {
    const payAmt = parseFloat(amount) || 0;
    if (!matchedBill || payAmt <= 0) {
      return null;
    }
    const dueAmt = matchedBill.amount;
    const cleared = Math.min(payAmt, dueAmt);
    const advance = Math.max(0, payAmt - dueAmt);
    return {
      cleared,
      advance,
      hasAdvance: advance > 0,
    };
  }, [matchedBill, amount]);

  // Record Payment Mutation
  const recordPaymentMutation = useMutation({
    mutationFn: async (opts: { confirmOverLimit?: boolean } = {}) => {
      const files = paymentMode !== 'Cash' ? proofFiles : [];
      const key = selectedCompany + '|' + files.map((f) => f.name + f.size).join(',');
      if (files.length && uploadedProof.current?.key !== key) {
        uploadedProof.current = { key, ids: await uploadFiles(selectedCompany, files) };
      }
      return api.post('/payments', {
        attachment_ids: files.length ? uploadedProof.current?.ids ?? [] : [],
        confirm_over_limit: !!opts.confirmOverLimit,
        company: selectedCompany,
        ref: selectedBillRef || undefined,
        bills: multi ? pickedRefs.map((ref) => ({ ref, amount: parseFloat(picks[ref]) })) : undefined,
        vendor: vendor.trim(),
        payment_mode: paymentMode,
        payment_date: paymentDate,
        amount: parseFloat(amount),
        bank_account: paymentMode !== 'Cash' ? bankAccount : undefined,
        instrument_ref: paymentMode !== 'Cash' ? instrumentRef.trim() : undefined,
        instrument_date: paymentMode === 'Bank Cheque' ? chequeDate : undefined,
      }, { timeout: 180000 });   // a big Tally can take long to save: giving up early would call a saved payment "failed"
    },
    onSuccess: (res) => {
      const data = res.data;
      setPaymentResult({
        vendor: vendor.trim(),
        ref: multi ? pickedRefs.join(', #') : selectedBillRef || 'General Advance',
        amount: parseFloat(amount),
        mode: paymentMode,
        clearedAmount: data.smart_split?.bill_amount_cleared ?? parseFloat(amount),
        advanceAmount: data.smart_split?.advance_amount ?? 0,
        company: selectedCompany,
        voucherNo: data.voucher_no,
        vchType: data.vch_type,
        tallyId: data.tally_id,
        folder: data.folder,
        queued: !!data.queued,
        message: data.message,
      });
      // Invalidate cache
      queryClient.invalidateQueries({ queryKey: ['unpaid_bills'] });
      queryClient.invalidateQueries({ queryKey: ['next-vch'] });
      queryClient.invalidateQueries({ queryKey: ['pending-summary'] });
      queryClient.invalidateQueries({ queryKey: ['pending'] });
      queryClient.invalidateQueries({ queryKey: ['statement'] });
      queryClient.invalidateQueries({ queryKey: ['audit_logs'] });
      queryClient.invalidateQueries({ queryKey: ['cash-status'] });
      refreshAttachments();
      setProofFiles([]);
      uploadedProof.current = null;
      setCashBlock(null);
      setNoticeAccepted(false);
      // Reset form
      setPicks({});
      setBySupplier(false);
      setSelectedBillRef('');
      setBillSearchInput('');
      setVendor('');
      setAmount('');
      setInstrumentRef('');
      setChequeDate(paymentDate || todayStr);
      setAutoDetectedCompany(null);
      if (data.queued) success('Saved, waiting for Tally', data.message);
      else success('Payment Recorded', `Payment recorded in ${selectedCompany} in Tally Prime!`);
    },
    onError: (err: any) => {
      const detail = err.response?.data?.detail;
      if (detail && typeof detail === 'object' && (detail.code === 'cash_limit' || detail.code === 'cash_day_notice')) {
        setNoticeAccepted(false);
        setCashBlock(detail);
        return;
      }
      const msg = (typeof detail === 'object' ? detail?.message : detail) || 'Failed to record payment in Tally Prime.';
      error('Payment Failed', msg);
    },
  });

  // Cash already paid to this supplier today (or this month) and what is still allowed
  const { data: cashStatus } = useQuery<any>({
    queryKey: ['cash-status', selectedCompany, vendor.trim(), paymentDate],
    enabled: paymentMode === 'Cash' && !!selectedCompany && !!paymentDate,
    staleTime: 10000,
    retry: false,
    queryFn: async () =>
      (await api.get('/payments/cash-status', {
        params: { company: selectedCompany, vendor: vendor.trim(), date: paymentDate },
      })).data,
  });

  // Handle Add Bank Ledger
  const handleAddBank = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newBankName.trim()) return;

    setIsAddingBank(true);
    try {
      await api.post('/masters/banks', {
        company: selectedCompany,
        bank_name: newBankName.trim(),
      });
      success('Bank Ledger Created', `Bank '${newBankName}' created in Tally Prime.`);
      addedBank.current = newBankName.trim();
      queryClient.invalidateQueries({ queryKey: ['masters'] });
      setBankAccount(newBankName.trim());
      setNewBankName('');
      setIsAddBankOpen(false);
    } catch {
      // Toast handled by api interceptor
    } finally {
      setIsAddingBank(false);
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();

    if (!multi && !matchedBill) {
      error('Choose the bill', 'Advance payments are not allowed. Pick the unpaid bill you are paying from the list.');
      return;
    }
    if (!vendor.trim()) {
      error('Vendor Required', 'Please enter or select the payee vendor.');
      return;
    }
    const numAmt = parseFloat(amount);
    if (isNaN(numAmt) || numAmt <= 0) {
      error('Invalid Amount', 'Please enter a valid disbursement amount greater than ₹0.');
      return;
    }
    for (const ref of multi ? pickedRefs : []) {
      const bill = supplierBills.find((b) => b.ref === ref);
      const part = parseFloat(picks[ref]);
      if (!bill) {
        error('Bill no longer unpaid', `Bill #${ref} is not in the unpaid list any more. Untick it and try again.`);
        return;
      }
      if (!(part > 0) || part > bill.amount + 0.004) {
        error('Check the amount', `Bill #${ref}: enter more than ₹0 and not more than ₹${bill.amount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}.`);
        return;
      }
    }
    if (!multi && matchedBill && numAmt > matchedBill.amount + 0.004) {
      error('More than is due', `Bill #${matchedBill.ref} has only ₹${matchedBill.amount.toLocaleString('en-IN', { minimumFractionDigits: 2 })} to pay. A payment above the bill (an advance) is not allowed.`);
      return;
    }

    if (paymentMode !== 'Cash' && !bankAccount) {
      error('Choose the bank', realBanks.length ? 'Choose the bank the money was paid from.' : 'This company has no bank ledger in Tally yet. Use "Add Bank" to create it.');
      return;
    }

    // Backend-matching instrument validations
    const inst = instrumentRef.trim();
    if (paymentMode === 'UPI') {
      if (!inst) {
        error('UTR Mandatory', 'UPI Reference / UTR Number is mandatory.');
        return;
      }
      if (inst.length !== 12 || !/^[A-Za-z0-9]+$/.test(inst)) {
        error('Invalid UPI UTR', `UPI UTR must be exactly 12 alphanumeric characters (received ${inst.length}).`);
        return;
      }
    } else if (paymentMode === 'Net Banking (NEFT)') {
      if (!inst) {
        error('UTR Mandatory', 'NEFT/RTGS Bank Reference is mandatory.');
        return;
      }
      if (inst.length < 8) {
        error('Invalid NEFT Ref', `NEFT Reference must be at least 8 alphanumeric characters.`);
        return;
      }
    } else if (paymentMode === 'Bank Cheque') {
      if (!inst) {
        error('Cheque Number Mandatory', 'Please provide the Cheque Number.');
        return;
      }
      if (!chequeDate) {
        error('Cheque Date Mandatory', 'Please select the Cheque Issue Date.');
        return;
      }
    }

    recordPaymentMutation.mutate({});
  };

  const parsedAmount = parseFloat(amount) || 0;

  // Other unpaid bills for the active vendor
  const vendorOtherBills = useMemo(() => {
    if (!vendor.trim()) return [];
    return allBills.filter(
      (b) =>
        b.vendor.toLowerCase() === vendor.trim().toLowerCase() &&
        b.ref.toLowerCase() !== selectedBillRef.toLowerCase()
    );
  }, [allBills, vendor, selectedBillRef]);

  return (
    <div className="w-full space-y-3">
      <PageHeader compact icon={IndianRupee} tone="success" title="Pay a Bill" subtitle={direct ? 'Money paid out with no bill (loan, expense, tax...). It is posted straight into Tally Prime.' : 'Pay a supplier by UPI, NEFT, cheque or cash. The payment is posted straight into Tally Prime.'}
        actions={<>
          <label className="flex items-center gap-1.5 text-2xs font-bold uppercase tracking-wider text-text-muted">
            <Building2 className="w-4 h-4 text-primary" /> Company *
            <select value={selectedCompany} aria-label="Company" onChange={(e) => { setSelectedCompany(e.target.value); setAutoDetectedCompany(null); }}
              className="bg-background border border-border text-text font-bold text-xs rounded-md px-2.5 py-1.5 normal-case tracking-normal focus:outline-none focus:border-primary cursor-pointer">
              {companies.length === 0 && <option value="">No company open in Tally Prime</option>}
              <CompanyOptions companies={companies} />
            </select>
          </label>
          {autoDetectedCompany && (
            <span className="text-2xs font-semibold px-2 py-0.5 rounded-full bg-primary/15 text-primary border border-primary/30 flex items-center gap-1">
              <Zap className="w-3 h-3 text-accent" /> Auto-Detected from Bill
            </span>
          )}
        </>} />

      {direct && <DirectEntryForm key={selectedCompany} company={selectedCompany} direction="out" tick={<NoBillTick checked onChange={setDirect} />} />}
      <div className={direct ? 'hidden' : 'space-y-3'}>

      <OfflineNotice asOf={masters?.as_of} what="Payments" />

      {/* 2-Column Balanced Accounting Layout (Eliminates Right Gap) */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] gap-4 w-full items-start">
        {/* Left column: the payment */}
        <div className="space-y-3">
          {/* Main Payment Form Card */}
          <div className="bg-surface border border-border rounded-xl shadow-xs p-4">
            <form onSubmit={handleSubmit} className="space-y-3">
              {/* Row: Payee Vendor & Payment Date */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                {/* Payee Vendor */}
                <div>
                  <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                    Pay to (supplier) <span className="text-error">*</span>
                  </label>
                  <input
                    type="text"
                    required
                    value={vendor}
                    onChange={(e) => handleSupplierChange(e.target.value)}
                    list="pay-suppliers"
                    autoComplete="off"
                    placeholder="Supplier name"
                    className="w-full bg-background border border-border text-text text-xs rounded py-2.5 px-3 focus:outline-none focus:border-primary transition-colors"
                  />
                  <datalist id="pay-suppliers">
                    {supplierNames.map((n) => <option key={n} value={n} />)}
                  </datalist>
                  {masters?.ledger_groups?.[vendor.trim()] && (
                    <span className="text-2xs text-text-muted mt-1 block" data-testid="party-group">Tally group: <b className="text-text">{masters.ledger_groups[vendor.trim()]}</b></span>
                  )}
                </div>

                {/* Payment Date */}
                <div>
                  <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                    Payment Date <span className="text-error">*</span>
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
                      value={paymentDate}
                      onChange={(e) => setPaymentDate(e.target.value)}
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

              {/* Smart Bill Number Entry with Multi-Company Auto-Detection */}
              <div className={bySupplier && showPicker ? 'hidden' : 'relative space-y-1'} ref={billDropdownRef}>
                <div className="flex items-center justify-between">
                  <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold">
                    Bill number (choose the unpaid bill you are paying) <span className="text-error">*</span>
                  </label>
                  {selectedBillRef && (
                    <button
                      type="button"
                      onClick={handleClearBill}
                      className="text-2xs text-primary hover:underline flex items-center gap-1"
                    >
                      <X className="w-3 h-3" /> Clear bill
                    </button>
                  )}
                </div>

                <div className="relative flex items-center">
                  <div className="absolute left-3 text-text-muted pointer-events-none">
                    <Search className="w-4 h-4" />
                  </div>

                  <input
                    type="text"
                    value={billSearchInput}
                    onChange={(e) => handleBillInputChange(e.target.value)}
                    onFocus={() => setIsBillDropdownOpen(true)}
                    onKeyDown={handleBillKeyDown}
                    role="combobox"
                    aria-expanded={isBillDropdownOpen}
                    aria-autocomplete="list"
                    placeholder="Type or pick the unpaid bill number (e.g. 32642, INV-001)"
                    className="w-full bg-background border border-border text-text text-xs rounded py-2.5 pl-9 pr-8 focus:outline-none focus:border-primary transition-colors"
                  />

                  <div className="absolute right-2 flex items-center gap-1">
                    {billSearchInput && (
                      <button
                        type="button"
                        tabIndex={-1}
                        onClick={handleClearBill}
                        className="p-1 text-text-muted hover:text-text rounded-full transition-colors"
                        title="Clear"
                      >
                        <X className="w-3.5 h-3.5" />
                      </button>
                    )}
                    <button
                      type="button"
                      tabIndex={-1}
                      onClick={() => setIsBillDropdownOpen(!isBillDropdownOpen)}
                      className="p-1 text-text-muted hover:text-text transition-colors"
                    >
                      <ChevronDown
                        className={`w-3.5 h-3.5 transition-transform duration-150 ${
                          isBillDropdownOpen ? 'rotate-180 text-primary' : ''
                        }`}
                      />
                    </button>
                  </div>
                </div>

                {/* Auto-fill confirmation notification */}
                <div className="flex items-center justify-between text-2xs min-h-[16px]">
                  {matchedBill ? (
                    <span className="text-success flex items-center gap-1 font-semibold">
                      <Check className="w-3.5 h-3.5" />
                      Matched Unpaid Bill #{matchedBill.ref}{matchedBill.voucher_no ? ` (Tally Vch ${matchedBill.voucher_no})` : ''} in {matchedBill.company} (Pending Due: ₹
                      {matchedBill.amount.toLocaleString('en-IN', { minimumFractionDigits: 2 })})
                    </span>
                  ) : selectedBillRef ? (
                    <span className="text-primary flex items-center gap-1 font-medium">
                      <Check className="w-3.5 h-3.5" />
                      Bill #{selectedBillRef} is not an unpaid bill here. Pick one from the list.
                    </span>
                  ) : billSearchInput.trim() ? (
                    <span className="text-text-muted">
                      No matching unpaid bill found. Advance payments are not allowed: pick an unpaid bill.
                    </span>
                  ) : (
                    <span className="text-text-muted">
                      Pick a bill: company, supplier and amount fill in by themselves.
                    </span>
                  )}
                </div>

                {/* Dropdown Suggestions */}
                {isBillDropdownOpen && (
                  <div ref={billListRef} className="absolute left-0 right-0 top-full mt-1 z-40 bg-surface border border-border rounded-lg shadow-xl max-h-56 overflow-y-auto">
                    <div className="px-3 py-1.5 bg-surface-raised border-b border-border text-2xs text-text-muted font-semibold flex justify-between">
                      <span>Unpaid Bills ({matchingBills.length})</span>
                      <span className="text-primary-light">Type to filter &middot; ↑↓ then Enter to pick</span>
                    </div>

                    <div
                      data-bidx={0}
                      className="px-3 py-2 text-2xs border-b border-border text-text-muted"
                    >
                      <span>Pick the bill you are paying. Advance payments are not allowed.</span>
                    </div>

                    {matchingBills.length > 0 ? (
                      matchingBills.map((b, bi) => {
                        const isSelected =
                          selectedBillRef.toLowerCase() === b.ref.toLowerCase();
                        const isHighlighted = billHighlight === bi + 1;
                        return (
                          <div
                            key={`${b.company}-${b.ref}-${b.vendor}`}
                            data-bidx={bi + 1}
                            onMouseEnter={() => setBillHighlight(bi + 1)}
                            onMouseDown={() => handleSelectBill(b)}
                            className={`px-3 py-2 text-xs cursor-pointer flex items-center justify-between border-b border-border/50 transition-colors ${
                              isHighlighted
                                ? 'bg-primary/25 ring-1 ring-inset ring-primary'
                                : isSelected
                                ? 'bg-primary/15 text-primary font-bold'
                                : 'text-text hover:bg-surface-raised'
                            }`}
                          >
                            <div>
                              <div className="flex items-center gap-2">
                                <span className="font-mono font-bold text-text">#{b.ref}</span>
                                {b.voucher_no && <span className="ml-1.5 text-3xs text-text-muted font-mono">Vch {b.voucher_no}</span>}
                                {b.pending && (
                                  <span className="ml-1.5 px-1.5 py-0.5 rounded bg-warn/15 text-warn text-3xs font-bold" title="Saved while Tally was offline">
                                    Not in Tally yet
                                  </span>
                                )}
                                <span className="text-text-muted">&bull;</span>
                                <span className="font-semibold text-text">{b.vendor}</span>
                              </div>
                              <div className="text-2xs text-text-muted flex items-center gap-2 mt-0.5">
                                <span className="px-1.5 py-0.2 rounded bg-surface-raised border border-border">
                                  {b.company}
                                </span>
                                <span>{b.item}</span>
                              </div>
                            </div>
                            <div className="text-right">
                              <span className="font-mono font-bold text-success text-xs">
                                ₹{b.amount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                              </span>
                              {isSelected && (
                                <span className="text-2xs text-primary block">Selected</span>
                              )}
                            </div>
                          </div>
                        );
                      })
                    ) : (
                      <div>
                        {billSearchInput.trim() && (
                          <div
                            onMouseDown={() => {
                              setSelectedBillRef(billSearchInput.trim());
                              setIsBillDropdownOpen(false);
                            }}
                            className="px-3 py-2 text-xs text-primary hover:bg-primary/10 cursor-pointer flex items-center justify-between font-semibold border-b border-border/50"
                          >
                            <span>Pay against bill #{billSearchInput.trim()}</span>
                            <Check className="w-3.5 h-3.5" />
                          </div>
                        )}
                        <div className="px-3 py-3 text-center text-xs text-text-muted">
                          No unpaid bills found matching &quot;{billSearchInput}&quot;. (Invoice may already be fully settled in Tally Prime).
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>

              {!showPicker && !!vendor.trim() && isCompanyBillsLoading && (
                <p className="text-2xs text-text-muted" role="status">Reading unpaid bills from Tally…</p>
              )}
              {!showPicker && matchedBill && <TdsNote bill={matchedBill} />}
              {showPicker && (
                <UnpaidBillPicker key={`${selectedCompany}|${vendor}`} bills={supplierBills} picks={ticked} onToggle={toggleBill} onAmount={changePickAmount} />
              )}
              <NoBillTick checked={false} onChange={setDirect} />

              {/* Payment Mode Selector Tabs */}
              <div>
                <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1.5">
                  Payment Method <span className="text-error">*</span>
                </label>
                <div
                  role="radiogroup"
                  aria-label="Payment method"
                  className="grid grid-cols-2 sm:grid-cols-4 gap-1.5 p-1 bg-surface-raised rounded-lg border border-border"
                >
                  {PAYMENT_MODES.map((mode) => (
                    <button
                      key={mode}
                      type="button"
                      role="radio"
                      aria-checked={paymentMode === mode}
                      // Keyboard: the selected method is one Enter stop; ←/→ or C/U/B/N change it.
                      tabIndex={paymentMode === mode ? 0 : -1}
                      data-enter-stop={paymentMode === mode ? '' : undefined}
                      onKeyDown={(e) => {
                        const i = PAYMENT_MODES.indexOf(paymentMode as (typeof PAYMENT_MODES)[number]);
                        const byLetter = PAYMENT_MODES.find((m) => m[0].toLowerCase() === e.key.toLowerCase()) ??
                          (e.key.toLowerCase() === 'n' ? 'Net Banking (NEFT)' : undefined);
                        let next: (typeof PAYMENT_MODES)[number] | undefined;
                        if (e.key === 'ArrowRight' || e.key === 'ArrowDown') next = PAYMENT_MODES[(i + 1) % PAYMENT_MODES.length];
                        else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') next = PAYMENT_MODES[(i - 1 + PAYMENT_MODES.length) % PAYMENT_MODES.length];
                        else if (byLetter && !e.ctrlKey && !e.altKey) next = byLetter;
                        if (next) {
                          e.preventDefault();
                          setPaymentMode(next);
                          const group = e.currentTarget.parentElement;
                          window.setTimeout(() => group?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus(), 0);
                        } else if (e.key === 'Enter') {
                          e.preventDefault();
                          focusSibling(e.currentTarget, e.shiftKey ? -1 : 1);
                        }
                      }}
                      onClick={() => setPaymentMode(mode)}
                      className={`py-2 text-2xs font-bold rounded-md transition-all cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-accent ${
                        paymentMode === mode
                          ? 'bg-primary text-white shadow-sm'
                          : 'text-text-muted hover:text-text hover:bg-surface'
                      }`}
                    >
                      {mode}
                    </button>
                  ))}
                </div>
              </div>

              {/* Row: Bank Account & Instrument / UTR */}
              <div className="grid grid-cols-1 md:grid-cols-12 gap-4">
                {/* Bank Ledger Selection */}
                {paymentMode !== 'Cash' ? (
                  <div className={paymentMode === 'Bank Cheque' ? 'md:col-span-4' : 'md:col-span-6'}>
                    <div className="flex items-center justify-between mb-1">
                      <label className="text-2xs uppercase tracking-wider text-text-muted font-bold">
                        Pay from (bank) <span className="text-error">*</span>
                      </label>
                      {canAddBank(user) && (
                        <button
                          type="button"
                          onClick={() => setIsAddBankOpen(true)}
                          className="text-primary hover:text-primary-hover flex items-center gap-1 text-2xs font-semibold cursor-pointer"
                        >
                          <PlusCircle className="w-3 h-3" />
                          <span>Add Bank</span>
                        </button>
                      )}
                    </div>
                    <select
                      value={bankAccount}
                      aria-label="Pay from (bank)"
                      onChange={(e) => setBankAccount(e.target.value)}
                      className="w-full bg-background border border-border text-text text-xs rounded py-2.5 px-3 focus:outline-none focus:border-primary cursor-pointer"
                    >
                      {realBanks.length === 0
                        ? <option value="">{canAddBank(user) || !user ? 'No bank ledger in Tally: use Add Bank' : 'No bank ledger in Tally: ask your administrator'}</option>
                        : realBanks.length > 1 && !bankAccount && <option value="">Choose the bank</option>}
                      {realBanks.map((b) => (
                        <option key={b} value={b}>
                          {b}
                        </option>
                      ))}
                    </select>
                    {bankAccount && masters?.bank_balances && bankAccount in masters.bank_balances && (
                      <span className={`text-2xs mt-1 block ${parsedAmount > 0 && parsedAmount > (masters.bank_balances[bankAccount] ?? 0) + 0.004 ? 'text-warn font-semibold' : 'text-text-muted'}`} data-testid="bank-balance">
                        Balance in Tally: {formatINR(masters.bank_balances[bankAccount])}{masters.as_of ? ` (copy of ${masters.as_of})` : ''}
                        {parsedAmount > 0 && parsedAmount > (masters.bank_balances[bankAccount] ?? 0) + 0.004 ? ': this payment is more than that' : ''}
                      </span>
                    )}
                  </div>
                ) : (
                  <div className="md:col-span-12">
                    <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                      Cash Account
                    </label>
                    <input
                      type="text"
                      disabled
                      value="Cash (In Hand)"
                      className="w-full bg-surface-raised border border-border text-text-muted text-xs rounded py-2.5 px-3"
                    />
                  </div>
                )}

                {/* Instrument / UTR Reference */}
                {paymentMode !== 'Cash' && (
                  <div className={paymentMode === 'Bank Cheque' ? 'md:col-span-4' : 'md:col-span-6'}>
                    <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                      {paymentMode === 'UPI' && 'UPI Reference / UTR (12 Alphanumeric) *'}
                      {paymentMode === 'Net Banking (NEFT)' && 'NEFT / RTGS Bank UTR (min 8 chars) *'}
                      {paymentMode === 'Bank Cheque' && 'Cheque / Leaf Number *'}
                    </label>
                    <div className="relative">
                      <CreditCard className="w-3.5 h-3.5 text-text-muted absolute left-2.5 top-3 pointer-events-none" />
                      <input
                        type="text"
                        required
                        value={instrumentRef}
                        onChange={(e) => setInstrumentRef(e.target.value)}
                        placeholder={
                          paymentMode === 'UPI'
                            ? '12-char UTR (e.g. 512345678901)'
                            : paymentMode === 'Net Banking (NEFT)'
                            ? 'Bank UTR (e.g. HDFCN12345678)'
                            : 'Cheque No (e.g. 004521)'
                        }
                        className="w-full bg-background border border-border text-text text-xs font-mono rounded py-2.5 pl-8 pr-3 focus:outline-none focus:border-primary"
                      />
                    </div>
                  </div>
                )}

                {/* Cheque Issue Date (Only visible when Bank Cheque is selected) */}
                {paymentMode === 'Bank Cheque' && (
                  <div className="md:col-span-4">
                    <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                      Cheque Issue Date <span className="text-error">*</span>
                    </label>
                    <div className="relative">
                      <Calendar className="w-3.5 h-3.5 text-primary absolute left-2.5 top-3 pointer-events-none" />
                      <input
                        type="date"
                        required
                        value={chequeDate}
                        onChange={(e) => setChequeDate(e.target.value)}
                        onClick={(e) => {
                          try {
                            e.currentTarget.showPicker();
                          } catch {
                            // Fallback
                          }
                        }}
                        className="w-full bg-background border border-border text-text text-xs rounded py-2.5 pl-8 pr-3 focus:outline-none focus:border-primary transition-colors cursor-pointer"
                        title="Click to select cheque leaf issue date"
                      />
                    </div>
                    <span className="text-3xs text-text-muted mt-1 block">
                      Date printed on physical cheque leaf.
                    </span>
                  </div>
                )}
              </div>

              {/* Disbursement Amount */}
              <div>
                <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                  Amount (₹) <span className="text-error">*</span>
                </label>
                <input
                  type="number"
                  step="0.01"
                  min="0.01"
                  required
                  value={amount}
                  onChange={(e) => setAmount(e.target.value)}
                  readOnly={multi}
                  title={multi ? `Total of the ${pickedRefs.length} ticked bills: change an amount on its bill line` : undefined}
                  placeholder="0.00"
                  className="w-full bg-background border border-border text-text text-base font-mono font-bold rounded py-2.5 px-3 focus:outline-none focus:border-primary transition-colors"
                />
              </div>

              {/* Cash rules: single payment limit + the day's cash to this supplier */}
              {paymentMode === 'Cash' && cashStatus && (() => {
                const amt = parseFloat(amount || '0') || 0;
                const overSingle = amt > cashStatus.single_limit;
                const dayTotal = Number(cashStatus.paid_today) + amt;
                const overDay = cashStatus.day_notice && dayTotal > cashStatus.day_limit;
                return (
                  <div
                    className={`rounded-lg border px-3 py-2 text-xs space-y-0.5 ${
                      overSingle ? 'border-error/40 bg-error/10 text-error'
                        : overDay ? 'border-warn/40 bg-warn/10 text-warn'
                        : 'border-border bg-surface-raised text-text'
                    }`}
                    role="status"
                  >
                    <div>
                      One cash payment can be at most <strong>₹{Number(cashStatus.single_limit).toLocaleString('en-IN')}</strong>.
                      {vendor.trim() && (
                        <> Cash to <strong>{vendor.trim()}</strong> on this date so far: <strong>₹{Number(cashStatus.paid_today).toLocaleString('en-IN')}</strong>.</>
                      )}
                    </div>
                    {overSingle && <div className="font-semibold">This amount is above the limit: pay it by UPI / NEFT / cheque, or split it.</div>}
                    {!overSingle && overDay && (
                      <div>
                        With this payment: <strong>₹{dayTotal.toLocaleString('en-IN')}</strong> in cash today. Above ₹
                        {Number(cashStatus.day_limit).toLocaleString('en-IN')} in a day may be disallowed under Income Tax section 40A(3); you will be asked to confirm.
                      </div>
                    )}
                    {!cashStatus.tally_checked && (
                      <div className="text-text-muted">Tally is offline: cash already in Tally is not counted yet.</div>
                    )}
                  </div>
                );
              })()}

              {/* Payment proof (optional, not for cash) */}
              {paymentMode !== 'Cash' && (
                <AttachmentPicker
                  label="Payment proof"
                  hint="UTR screenshot, cheque photo or bank advice: JPG, PNG or PDF, up to 10 MB each."
                  files={proofFiles}
                  onChange={setProofFiles}
                  disabled={recordPaymentMutation.isPending}
                />
              )}

              {/* Submit CTA */}
              <div className="pt-4 border-t border-border flex justify-end">
                <button
                  type="submit"
                  disabled={recordPaymentMutation.isPending}
                  className="w-full sm:w-auto bg-primary hover:bg-primary-hover text-white font-bold text-xs px-7 py-3 rounded-lg shadow-sm hover:shadow transition-all flex items-center justify-center gap-2 disabled:opacity-50 cursor-pointer"
                >
                  <IndianRupee className="w-4 h-4" />
                  <span>
                    {recordPaymentMutation.isPending
                      ? `Recording in ${selectedCompany}...`
                      : `Post Payment to ${selectedCompany} in Tally Prime`}
                  </span>
                </button>
              </div>
            </form>
          </div>
        </div>

        {/* Right Column (5/12): Live Voucher Preview & How this payment is applied */}
        <div className="space-y-3 xl:max-h-[calc(100vh-235px)] xl:overflow-y-auto xl:pr-1">
          {/* Live Digital Voucher Preview Card */}
          <div className="bg-surface border border-border rounded-xl p-3.5 shadow-xs space-y-2.5">
            <div className="flex items-center justify-between pb-2 border-b border-border">
              <div className="flex items-center gap-2">
                <FileText className="w-3.5 h-3.5 text-success" />
                <h3 className="font-bold text-2xs uppercase tracking-wider text-text">
                  Payment Voucher Preview
                </h3>
              </div>
              <span className="text-3xs font-mono uppercase bg-success/10 text-success px-2 py-0.5 rounded font-bold">
                Payment Vch
              </span>
            </div>

            {/* Voucher Body */}
            <div className="bg-surface-raised rounded-lg p-2.5 border border-border space-y-2">
              <div className="flex justify-between items-center text-xs">
                <span className="text-text-muted">Company:</span>
                <span className="font-bold text-text flex items-center gap-1.5">
                  <span>{selectedCompany}</span>
                  {autoDetectedCompany && (
                    <span className="text-3xs text-primary font-normal bg-primary/10 px-1.5 py-0.2 rounded">
                      Auto-detected
                    </span>
                  )}
                </span>
              </div>
              <div className="flex justify-between items-center text-xs" data-testid="preview-vch-no"
                title="Tally gives the final number when the payment is saved; it is shown after posting.">
                <span className="text-text-muted">Tally Vch No.:</span>
                <span className="font-mono font-bold text-text">
                  {nextVch?.next ? <>Payment {nextVch.next} <span className="text-3xs font-normal text-text-muted">(expected)</span></> : <span className="text-text-muted font-normal">given by Tally</span>}
                </span>
              </div>
              <div className="flex justify-between items-center text-xs">
                <span className="text-text-muted">Voucher Date:</span>
                <span className="font-semibold text-text">{paymentDate || 'N/A'}</span>
              </div>
              <div className="flex justify-between items-center text-xs">
                <span className="text-text-muted">Against Bill #:</span>
                <span className="font-mono font-bold text-primary">
                  {multi ? `${pickedRefs.length} bills` : selectedBillRef ? `#${selectedBillRef}` : 'Choose a bill'}
                </span>
              </div>
              {multi && (
                <div className="max-h-24 overflow-y-auto space-y-0.5" data-testid="preview-bills">
                  {pickedRefs.map((ref) => (
                    <div key={ref} className="flex justify-between text-2xs">
                      <span className="font-mono text-text-muted">#{ref}</span>
                      <span className="font-mono text-text">{formatINR(parseFloat(picks[ref]) || 0)}</span>
                    </div>
                  ))}
                </div>
              )}

              <div className="border-t border-border pt-2 space-y-1.5 text-xs">
                {/* Debit Line (Vendor) */}
                <div className="flex justify-between items-center">
                  <div className="flex items-center gap-1.5">
                    <span className="text-3xs font-bold text-primary bg-primary/10 px-1 rounded">Dr</span>
                    <span className="text-text">{vendor || 'Supplier'}</span>
                    <GroupTag group={groupFor(masters?.ledger_groups, vendor, 'Sundry Creditors')} />
                  </div>
                  <span className="font-mono font-bold text-text">
                    ₹{parsedAmount > 0 ? parsedAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 }) : '0.00'}
                  </span>
                </div>

                {/* Credit Line (Bank/Cash) */}
                <div className="flex justify-between items-center">
                  <div className="flex items-center gap-1.5">
                    <span className="text-3xs font-bold text-success bg-success/10 px-1 rounded">Cr</span>
                    <span className="text-text">{paymentMode === 'Cash' ? 'Cash Account' : bankAccount}</span>
                    <GroupTag group={paymentMode === 'Cash' ? 'Cash-in-Hand' : groupFor(masters?.ledger_groups, bankAccount, bankAccount ? 'Bank Accounts' : '')} />
                  </div>
                  <span className="font-mono font-bold text-text">
                    ₹{parsedAmount > 0 ? parsedAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 }) : '0.00'}
                  </span>
                </div>

                {/* Method / Instrument */}
                <div className="flex justify-between items-center text-3xs text-text-muted pt-0.5">
                  <span>Reference / UTR:</span>
                  <span className="font-mono font-medium text-text">
                    {paymentMode === 'Bank Cheque'
                      ? `Cheque #${instrumentRef || '—'} (Issue Date: ${chequeDate ? formatDisplayDate(chequeDate) : 'N/A'})`
                      : instrumentRef
                      ? `${paymentMode} • ${instrumentRef}`
                      : paymentMode}
                  </span>
                </div>
              </div>

              {/* Live Smart Split Preview Breakdown */}
              {splitPreview && (
                <div className="border-t border-border pt-2 space-y-1.5">
                  <div className="flex items-center gap-1 text-3xs font-bold text-primary uppercase tracking-wider">
                    <Layers className="w-3 h-3" />
                    <span>Smart Split Allocation:</span>
                  </div>
                  <div className="grid grid-cols-2 gap-2 text-xs">
                    <div className="p-1.5 bg-background rounded border border-border">
                      <span className="text-3xs text-text-muted block">Settling Bill:</span>
                      <span className="font-mono font-bold text-success">
                        ₹{splitPreview.cleared.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                      </span>
                    </div>
                    <div className={`p-1.5 bg-background rounded border ${splitPreview.hasAdvance ? 'border-accent bg-accent/5' : 'border-border'}`}>
                      <span className="text-3xs text-text-muted block">More than the bill:</span>
                      <span className={`font-mono font-bold ${splitPreview.hasAdvance ? 'text-error' : 'text-text-muted'}`}>
                        {splitPreview.hasAdvance ? `₹${splitPreview.advance.toLocaleString('en-IN', { minimumFractionDigits: 2 })} (not allowed)` : '₹0.00'}
                      </span>
                    </div>
                  </div>
                </div>
              )}

              {/* Total Payable */}
              <div className="border-t border-border pt-2 flex justify-between items-baseline">
                <span className="text-2xs uppercase font-bold text-text-muted">Total paid:</span>
                <span className="text-base font-mono font-bold text-success">
                  ₹{parsedAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                </span>
              </div>
            </div>
          </div>

          {/* Live Bill Settlement Pathway / Timeline Card */}
          {matchedBill && (() => {
            const origAmt = matchedBill.original_amount || matchedBill.amount;
            const priorPaid =
              matchedBill.original_amount && matchedBill.original_amount > matchedBill.amount
                ? matchedBill.original_amount - matchedBill.amount
                : 0;
            const currentDue = matchedBill.amount;
            const currentDisbursed = parsedAmount;
            const billCleared = Math.min(currentDisbursed, currentDue);
            const excessAdvance = Math.max(0, currentDisbursed - currentDue);
            const projectedRemaining = Math.max(0, currentDue - currentDisbursed);
            const isFullSettlement = currentDisbursed >= currentDue && currentDue > 0;
            const isPartialSettlement = currentDisbursed > 0 && currentDisbursed < currentDue;
            const percentSettled = currentDue > 0
              ? Math.min(100, Math.round((currentDisbursed / currentDue) * 100))
              : 100;

            return (
              <div className="bg-surface border border-border/80 rounded-xl p-3.5 shadow-xs space-y-2.5 relative overflow-hidden">
                {/* Card Header with Status Pill */}
                <div className="flex items-center justify-between pb-2 border-b border-border">
                  <div className="flex items-center gap-2">
                    <div className="w-6 h-6 rounded-md bg-primary/10 border border-primary/20 flex items-center justify-center text-primary">
                      <GitCommit className="w-3.5 h-3.5" />
                    </div>
                    <div>
                      <h4 className="text-2xs font-bold uppercase tracking-wider text-text flex items-center gap-1.5">
                        <span>How this payment is applied</span>
                        <span className="inline-block w-1.5 h-1.5 rounded-full bg-emerald-400 animate-ping" />
                      </h4>
                      <p className="text-3xs text-text-muted">Ledger impact for Bill #{matchedBill.ref}</p>
                    </div>
                  </div>
                  <span className={`text-3xs font-mono font-bold px-2 py-0.5 rounded-full border ${
                    isFullSettlement
                      ? (excessAdvance > 0
                          ? 'bg-accent/10 text-accent border-accent/30'
                          : 'bg-success/10 text-success border-success/30')
                      : isPartialSettlement
                      ? 'bg-warn/10 text-warn border-warn/30'
                      : 'bg-primary/10 text-primary border-primary/20'
                  }`}>
                    {isFullSettlement
                      ? (excessAdvance > 0 ? `✨ 100% Cleared + ₹${formatINR(excessAdvance).replace('₹', '')} Advance` : '✨ 100% Fully Settled')
                      : isPartialSettlement
                      ? `⏳ Partial (${percentSettled}%)`
                      : `Bill #${matchedBill.ref}`}
                  </span>
                </div>

                {/* Visual Progress Bar Gauge */}
                <div className="space-y-1 bg-surface-raised px-2.5 py-1.5 rounded-lg border border-border/70">
                  <div className="flex justify-between items-center text-3xs">
                    <span className="text-text-muted font-medium">Applied to bills</span>
                    <span className="font-mono font-bold text-text">
                      {excessAdvance > 0 ? (
                        <span>
                          <span className="text-success">100% Settled</span> • <span className="text-accent">+{formatINR(excessAdvance)} Advance</span>
                        </span>
                      ) : (
                        <span>{percentSettled}% of {formatINR(currentDue)}</span>
                      )}
                    </span>
                  </div>
                  <div className="w-full h-1.5 rounded-full bg-background border border-border overflow-hidden flex">
                    {priorPaid > 0 && (
                      <div
                        style={{ width: `${Math.min(100, Math.round((priorPaid / origAmt) * 100))}%` }}
                        className="h-full bg-purple-500"
                        title={`Prior payments: ${formatINR(priorPaid)}`}
                      />
                    )}
                    <div
                      style={{ width: `${percentSettled}%` }}
                      className={`h-full transition-all duration-300 ${
                        isFullSettlement ? 'bg-gradient-to-r from-success to-teal-400' : 'bg-primary'
                      }`}
                      title={`This payment clears: ${formatINR(billCleared)}`}
                    />
                  </div>
                  <div className="flex justify-between items-center text-3xs text-text-muted pt-0.5">
                    <span>Invoice: {formatINR(origAmt)}</span>
                    {excessAdvance > 0 ? (
                      <span className="text-accent font-semibold">Total Paid: {formatINR(currentDisbursed)} (Overpay: +{formatINR(excessAdvance)})</span>
                    ) : (
                      <span>Outstanding Due: {formatINR(currentDue)}</span>
                    )}
                  </div>
                </div>

                {/* Connected Step-by-Step Modern Stepper */}
                <div className="relative pl-6 space-y-2 before:absolute before:left-[9px] before:top-2 before:bottom-2 before:w-0.5 before:bg-border">
                  {/* Step 1: Bill Invoiced */}
                  <div className="relative group">
                    <div className="absolute -left-6 top-0.5 w-5 h-5 rounded-full bg-surface border-2 border-info/60 flex items-center justify-center text-info shadow-xs">
                      <Receipt className="w-2.5 h-2.5" />
                    </div>
                    <div className="bg-surface-raised border border-border/60 hover:border-border rounded-lg px-2.5 py-1.5 transition-colors">
                      <div className="flex items-center justify-between text-xs">
                        <span className="font-semibold text-text">Bill Invoiced</span>
                        <span className="font-mono font-bold text-info">
                          +{formatINR(origAmt)}
                        </span>
                      </div>
                      <div className="text-3xs text-text-muted mt-0.5 flex items-center gap-1.5">
                        <span>📅 {formatDisplayDate(matchedBill.date)}</span>
                        <span>•</span>
                        <span className="truncate max-w-[160px]">📦 {matchedBill.item || 'Goods / Services'}</span>
                      </div>
                    </div>
                  </div>

                  {/* Step 2 (Conditional): Prior Disbursements */}
                  {priorPaid > 0 && (
                    <div className="relative group">
                      <div className="absolute -left-6 top-0.5 w-5 h-5 rounded-full bg-surface border-2 border-info/60 flex items-center justify-center text-info shadow-xs">
                        <History className="w-2.5 h-2.5" />
                      </div>
                      <div className="bg-surface-raised border border-border/60 hover:border-border rounded-lg px-2.5 py-1.5 transition-colors">
                        <div className="flex items-center justify-between text-xs">
                          <span className="font-semibold text-text">Prior Payments Cleared</span>
                          <span className="font-mono font-bold text-info">
                            -{formatINR(priorPaid)}
                          </span>
                        </div>
                        <div className="text-3xs text-text-muted mt-0.5">
                          Verified against Tally Prime General Ledger
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Step 3: Current Disbursement */}
                  <div className="relative group">
                    <div className="absolute -left-6 top-0.5 w-5 h-5 rounded-full bg-surface border-2 border-success flex items-center justify-center text-success shadow-xs animate-pulse">
                      {paymentMode === 'Bank Cheque' ? (
                        <Landmark className="w-2.5 h-2.5" />
                      ) : paymentMode === 'UPI' ? (
                        <Smartphone className="w-2.5 h-2.5" />
                      ) : paymentMode === 'Net Banking (NEFT)' ? (
                        <Building2 className="w-2.5 h-2.5" />
                      ) : (
                        <CreditCard className="w-2.5 h-2.5" />
                      )}
                    </div>
                    <div className="bg-surface-raised border border-success/30 rounded-lg px-2.5 py-1.5 shadow-2xs">
                      <div className="flex items-center justify-between text-xs">
                        <span className="font-bold text-text flex items-center gap-1.5">
                          <span>This payment</span>
                          <span className="text-3xs font-medium px-1.5 py-0.2 rounded bg-success/10 text-success">
                            {paymentMode}
                          </span>
                        </span>
                        <span className="font-mono font-extrabold text-success">
                          -{currentDisbursed > 0 ? formatINR(currentDisbursed) : '₹0.00'}
                        </span>
                      </div>
                      <div className="text-3xs text-text-muted mt-0.5">
                        {paymentMode === 'Bank Cheque' ? (
                          <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
                            <span>🏦 {bankAccount}</span>
                            <span>•</span>
                            <span className="font-mono text-text">Cheque #{instrumentRef || '—'}</span>
                            <span>•</span>
                            <span>Issue Date: {chequeDate ? formatDisplayDate(chequeDate) : 'N/A'}</span>
                          </div>
                        ) : paymentMode !== 'Cash' ? (
                          <div className="flex items-center gap-1.5">
                            <span>🏦 {bankAccount}</span>
                            {instrumentRef && (
                              <>
                                <span>•</span>
                                <span className="font-mono text-text">Ref: {instrumentRef}</span>
                              </>
                            )}
                          </div>
                        ) : (
                          <div>💵 Cash Account (In Hand)</div>
                        )}
                      </div>

                      {/* Explicit Smart Split Allocation Pills when Disbursement exceeds Bill */}
                      {excessAdvance > 0 && (
                        <div className="mt-1.5 pt-1.5 border-t border-border/50 grid grid-cols-2 gap-1.5 text-3xs font-mono">
                          <div className="flex items-center justify-between px-2 py-0.5 rounded bg-success/10 border border-success/20">
                            <span className="text-success font-sans font-semibold flex items-center gap-1">
                              <Check className="w-2.5 h-2.5" /> Clears Bill:
                            </span>
                            <span className="text-success font-bold">{formatINR(billCleared)}</span>
                          </div>
                          <div className="flex items-center justify-between px-2 py-0.5 rounded bg-accent/10 border border-accent/25">
                            <span className="text-accent font-sans font-semibold flex items-center gap-1">
                              <Sparkles className="w-2.5 h-2.5" /> Overpay Advance:
                            </span>
                            <span className="text-accent font-bold">+{formatINR(excessAdvance)}</span>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </div>

                {/* Step 4: Real-time Outcome Card */}
                <div className={`rounded-lg p-2.5 border transition-all ${
                  isFullSettlement
                    ? (excessAdvance > 0
                        ? 'bg-gradient-to-r from-success/20 via-surface-raised to-accent/10 border-accent/30 text-text'
                        : 'bg-gradient-to-r from-success/20 via-surface-raised to-teal-950/15 border-success/35 text-text')
                    : isPartialSettlement
                    ? 'bg-gradient-to-r from-warn/20 via-surface-raised to-warn/10 border-warn/35 text-text'
                    : 'bg-surface-raised border-border text-text-muted'
                }`}>
                  <div className="flex items-center justify-between gap-2.5">
                    <div className="flex items-center gap-2">
                      <div className={`p-1 rounded-md shrink-0 ${
                        isFullSettlement
                          ? (excessAdvance > 0 ? 'bg-accent/20 text-accent' : 'bg-success/20 text-success')
                          : isPartialSettlement
                          ? 'bg-warn/20 text-warn'
                          : 'bg-surface border border-border text-text-muted'
                      }`}>
                        {isFullSettlement ? (
                          excessAdvance > 0 ? <Sparkles className="w-3.5 h-3.5" /> : <CheckCircle2 className="w-3.5 h-3.5" />
                        ) : isPartialSettlement ? (
                          <Clock className="w-3.5 h-3.5" />
                        ) : (
                          <GitCommit className="w-3.5 h-3.5" />
                        )}
                      </div>
                      <div>
                        <div className="text-3xs uppercase tracking-wider font-bold text-text-muted">
                          Projected Balance After Posting
                        </div>
                        <div className="text-2xs font-semibold text-text">
                          {isFullSettlement ? (
                            excessAdvance > 0 ? (
                              <span className="text-success font-bold">
                                Bill #{matchedBill.ref} 100% Cleared <span className="text-accent">+ {formatINR(excessAdvance)} Advance</span>
                              </span>
                            ) : (
                              <span className="text-success font-bold">
                                Bill #{matchedBill.ref} 100% Fully Settled
                              </span>
                            )
                          ) : isPartialSettlement ? (
                            <span className="text-warn font-medium">
                              Partial payment: {formatINR(projectedRemaining)} remains open
                            </span>
                          ) : (
                            <span>Enter payment amount to preview projected balance</span>
                          )}
                        </div>
                      </div>
                    </div>

                    <div className="text-right shrink-0">
                      {excessAdvance > 0 ? (
                        <div className="space-y-0.5">
                          <div className="text-3xs font-mono font-bold text-success">
                            Bill Due: ₹0.00
                          </div>
                          <div className="text-2xs font-mono font-extrabold text-accent">
                            Adv: +{formatINR(excessAdvance)}
                          </div>
                        </div>
                      ) : (
                        <div>
                          <div className={`font-mono text-sm font-extrabold ${
                            isFullSettlement ? 'text-success' : isPartialSettlement ? 'text-warn' : 'text-text'
                          }`}>
                            {formatINR(projectedRemaining)}
                          </div>
                          <span className="text-3xs text-text-muted block">Liability Left</span>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            );
          })()}

          {/* Supplier Pending Invoices / Quick Settle Card - Only displayed when no bill is entered */}
          {!multi && !bySupplier && !selectedBillRef && !billSearchInput.trim() && (
            <div className="bg-surface border border-border rounded-xl p-5 shadow-xs space-y-3">
              <div className="flex items-center justify-between pb-2 border-b border-border">
                <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-text">
                  <Clock className="w-4 h-4 text-text-muted" />
                  <span>
                    {vendor.trim()
                      ? `Other Unpaid Invoices for ${vendor}`
                      : `Unpaid bills in ${selectedCompany}`}
                  </span>
                </div>
                <span className="text-2xs text-text-muted">Quick Settle</span>
              </div>

              <div className="space-y-2">
                {(vendor.trim() && vendorOtherBills.length > 0
                  ? vendorOtherBills.slice(0, 4)
                  : allBills.filter((b) => b.company === selectedCompany).slice(0, 4)
                ).map((b) => (
                  <div
                    key={`${b.company}-${b.ref}`}
                    className="p-2.5 bg-surface-raised rounded-lg border border-border flex items-center justify-between text-xs"
                  >
                    <div>
                      <div className="font-bold text-text">{b.vendor}</div>
                      <div className="text-2xs text-text-muted flex items-center gap-1 mt-0.5">
                        <span className="font-mono">#{b.ref}</span>
                        <span>&bull;</span>
                        <span>{b.item}</span>
                        {b.voucher_no && (
                          <>
                            <span>&bull;</span>
                            <span className="font-mono">Vch {b.voucher_no}</span>
                          </>
                        )}
                      </div>
                    </div>
                    <div className="flex items-center gap-3">
                      <span className="font-mono font-bold text-text">
                        ₹{b.amount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                      </span>
                      <button
                        type="button"
                        onClick={() => handleSelectBill(b)}
                        className="px-2.5 py-1 bg-primary/10 hover:bg-primary text-primary hover:text-white rounded text-2xs font-bold transition-colors cursor-pointer"
                      >
                        Settle
                      </button>
                    </div>
                  </div>
                ))}

                {((vendor.trim() && vendorOtherBills.length === 0) || allBills.length === 0) && (
                  <div className="py-5 text-center text-xs text-text-muted">
                    No other unpaid bills for this supplier.
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Add Bank Modal */}
      {isAddBankOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4">
          <div className="bg-surface border border-border rounded-xl shadow-2xl max-w-sm w-full p-5 space-y-4">
            <div className="flex items-center justify-between pb-2 border-b border-border">
              <h3 className="font-bold text-xs text-text">Create New Bank Ledger</h3>
              <button
                onClick={() => setIsAddBankOpen(false)}
                className="text-text-muted hover:text-text cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <form onSubmit={handleAddBank} className="space-y-4">
              <div>
                <label className="block text-2xs uppercase tracking-wider text-text-muted font-bold mb-1">
                  Bank Name *
                </label>
                <input
                  type="text"
                  required
                  value={newBankName}
                  onChange={(e) => setNewBankName(e.target.value)}
                  placeholder="e.g. State Bank of India"
                  className="w-full bg-background border border-border text-text text-xs rounded py-2 px-3 focus:outline-none focus:border-primary"
                />
              </div>
              <div className="flex justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setIsAddBankOpen(false)}
                  className="px-4 py-1.5 text-xs text-text-muted rounded border border-border hover:bg-surface-raised cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={isAddingBank}
                  className="px-4 py-1.5 text-xs font-bold text-white bg-primary hover:bg-primary-hover rounded shadow disabled:opacity-50 cursor-pointer"
                >
                  {isAddingBank ? 'Creating...' : 'Create Bank'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Cash rules: refused (single limit) or day notice to confirm */}
      {cashBlock && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" role="dialog" aria-modal="true" aria-label="Cash limit">
          <div className={`bg-surface border rounded-xl shadow-2xl max-w-md w-full p-5 space-y-3 ${cashBlock.code === 'cash_limit' ? 'border-error/40' : 'border-warn/40'}`}>
            <h3 className="font-bold text-sm text-text flex items-center gap-2">
              <span className={cashBlock.code === 'cash_limit' ? 'text-error' : 'text-warn'}>⚠</span>
              {cashBlock.code === 'cash_limit' ? 'Cash payment not allowed' : 'Cash above the day limit'}
            </h3>
            <p className="text-xs text-text-muted">{cashBlock.message}</p>
            {cashBlock.code === 'cash_day_notice' && (
              <label className="flex items-start gap-2 text-xs text-text">
                <input type="checkbox" checked={noticeAccepted} onChange={(e) => setNoticeAccepted(e.target.checked)} className="mt-0.5" />
                I understand — post in cash anyway (this is recorded in the audit log)
              </label>
            )}
            <div className="flex justify-end gap-2">
              <button
                type="button"
                data-dialog-close
                autoFocus
                onClick={() => {
                  setCashBlock(null);
                  setNoticeAccepted(false);
                }}
                className="px-3 py-1.5 text-xs font-bold rounded bg-primary text-white hover:bg-primary-hover"
              >
                {cashBlock.code === 'cash_limit' ? 'OK' : 'Change the payment'}
              </button>
              {cashBlock.code === 'cash_day_notice' && (
                <button
                  type="button"
                  disabled={!noticeAccepted}
                  onClick={() => {
                    setCashBlock(null);
                    recordPaymentMutation.mutate({ confirmOverLimit: true });
                  }}
                  className="px-3 py-1.5 text-xs rounded border border-warn/40 text-warn hover:bg-warn/10 disabled:opacity-40"
                >
                  Post in cash
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Payment Success Dialog */}
      {paymentResult && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4" role="dialog" aria-modal="true">
          <div className="bg-surface border border-border rounded-xl shadow-2xl max-w-md w-full p-6 space-y-4 animate-in fade-in zoom-in-95 duration-150">
            <div className="flex items-center justify-between pb-3 border-b border-border">
              <div className={`flex items-center gap-2 ${paymentResult.queued ? 'text-warn' : 'text-success'}`}>
                <CheckCircle2 className="w-5 h-5" />
                <h3 className="font-bold text-sm text-text">
                  {paymentResult.queued ? 'Payment saved. Waiting for Tally' : 'Payment Recorded in Tally Prime!'}
                </h3>
              </div>
              <button
                data-dialog-close
                onClick={() => { setPaymentResult(null); if (backTo) navigate(`/bank-reconcile?open=${encodeURIComponent(backTo)}`); }}
                className="text-text-muted hover:text-text p-1 transition-colors rounded cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {paymentResult.queued && <p className="text-xs text-text-muted">{paymentResult.message}</p>}
            <div className="p-4 bg-surface-raised rounded-lg border border-border space-y-2.5 text-xs">
              <div className="flex justify-between">
                <span className="text-text-muted">Company:</span>
                <span className="font-bold text-primary">{paymentResult.company}</span>
              </div>
              <VoucherInfo vchType={paymentResult.vchType} vchNo={paymentResult.voucherNo} tallyId={paymentResult.tallyId}/>
              <div className="flex justify-between">
                <span className="text-text-muted">Supplier:</span>
                <span className="font-bold text-text">{paymentResult.vendor}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-text-muted">Payment Mode:</span>
                <span className="font-semibold text-text">{paymentResult.mode}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-text-muted">{paymentResult.ref.includes(', #') ? 'Cleared Against Bills:' : 'Cleared Against Bill:'}</span>
                <span className="font-mono font-bold text-success">
                  #{paymentResult.ref} (₹{paymentResult.clearedAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 })})
                </span>
              </div>
              {paymentResult.advanceAmount > 0 && (
                <div className="flex justify-between text-accent border-t border-border pt-1.5">
                  <span>Advance Recorded (On Account):</span>
                  <span className="font-mono font-bold">
                    ₹{paymentResult.advanceAmount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                  </span>
                </div>
              )}
              <div className="flex justify-between border-t border-border pt-2">
                <span className="text-text-muted font-bold">Total Payment:</span>
                <span className="font-mono font-bold text-success text-base">
                  ₹{paymentResult.amount.toLocaleString('en-IN', { minimumFractionDigits: 2 })}
                </span>
              </div>
            </div>

            <div className="flex justify-end pt-2">
              <button
                onClick={() => { setPaymentResult(null); if (backTo) navigate(`/bank-reconcile?open=${encodeURIComponent(backTo)}`); }}
                className="px-6 py-2 bg-primary text-white text-xs font-bold rounded-lg shadow hover:bg-primary-hover transition-colors cursor-pointer"
              >
                Done
              </button>
            </div>
          </div>
        </div>
      )}
      </div>
    </div>
  );
};
