import React from 'react';
import { NavLink } from 'react-router-dom';
import {
  ArrowLeftRight, BadgePercent, BarChart3, BookOpen, ChevronsLeft, ChevronsRight, CloudUpload, Coins, FilePlus2, FileSpreadsheet, FileText, HandCoins, Home,
  IndianRupee, Landmark, Layers, NotebookPen, Receipt, Scale, ShieldCheck, Sigma, TrendingUp, Users,
} from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import { NAV_SHORTCUTS } from '../../keyboard/keyboard';
import { Kbd } from '../../keyboard/KeyboardShortcuts';
import { useCanUsePending, usePendingSummary } from '../Pending/usePending';
import { useTdsSettings } from '../Tds/useTds';

type Icon = React.ComponentType<{ className?: string }>;
interface Item { to: string; label: string; hintText?: string; icon: Icon; visible: boolean; end?: boolean; badge?: number; badgeTone?: 'error' | 'warn' }
interface Group { title: string; items: Item[] }
const hintFor = (to: string) => NAV_SHORTCUTS.find((s) => s.to === to)?.hint;

/** The menu is grouped by job (Enter, Money, Tax, Reports, Admin), not by suppliers and customers. Each person sees only what their permissions allow. */
export function useMenuGroups(): Group[] {
  const { hasPermission, isAdmin, selectedCompany } = useAuth();
  const tds = useTdsSettings(selectedCompany);
  const canUsePending = useCanUsePending();
  const { data: pending } = usePendingSummary();
  const waiting = pending?.total_open ?? 0;
  const groups: Group[] = [
    { title: '', items: [{ to: '/', label: 'Today', icon: Home, visible: true, end: true }] },
    { title: 'Enter', items: [
      { to: '/add-bill', label: 'Bill', icon: FilePlus2, visible: hasPermission('add_bill') },
      { to: '/pay-bill', label: 'Payment', icon: IndianRupee, visible: hasPermission('pay_bill') },
      { to: '/add-invoice', label: 'Invoice', icon: FileText, visible: hasPermission('add_invoice') },
      { to: '/receive-payment', label: 'Receipt', icon: HandCoins, visible: hasPermission('receive_payment') },
      { to: '/contra', label: 'Contra', hintText: 'Cash deposit, cash withdrawal and bank transfer', icon: ArrowLeftRight, visible: hasPermission('pay_bill') },
      { to: '/journal', label: 'Journal', hintText: 'Non-cash adjustments (depreciation, accruals, ledger transfers)', icon: NotebookPen, visible: hasPermission('journal') },
      { to: '/import', label: 'Import from Excel', hintText: 'Many bills, invoices, payments or receipts at once from the Excel template', icon: FileSpreadsheet, visible: hasPermission('add_bill') || hasPermission('add_invoice') || hasPermission('pay_bill') || hasPermission('receive_payment') },
    ] },
    { title: 'Money', items: [
      { to: '/to-pay', label: 'What to pay', hintText: 'Creditors: money you owe suppliers and the government', icon: Landmark, visible: hasPermission('unpaid_bills') || hasPermission('reports') },
      { to: '/unpaid-invoices', label: 'What to collect', hintText: 'Debtors: money your customers owe you', icon: Coins, visible: hasPermission('customers') },
      { to: '/suppliers', label: 'Supplier statements', icon: BookOpen, visible: hasPermission('all_suppliers') },
      { to: '/customers', label: 'Customer statements', icon: Users, visible: hasPermission('customers') },
      { to: '/bank-reconcile', label: 'Bank reconciliation', hintText: 'Match the bank statement with Tally', icon: Scale, visible: hasPermission('bank_reconcile') },
    ] },
    { title: 'Tax', items: [
      // TDS is off until an administrator switches it on for the company (Settings > Rules > TDS)
      { to: '/tds', label: 'TDS', icon: BadgePercent, visible: (hasPermission('reports') || hasPermission('all_suppliers')) && !!tds.data?.enabled },
      { to: '/gst', label: 'GST', hintText: 'GST collected on sales and paid on purchases, by month', icon: Receipt, visible: hasPermission('reports') },
    ] },
    { title: 'Reports', items: [
      { to: '/reports', label: 'Bills & payments', icon: BarChart3, visible: hasPermission('reports') },
      { to: '/profit-loss', label: 'Profit & Loss', hintText: 'Trading and Profit & Loss account, as in Tally', icon: TrendingUp, visible: hasPermission('reports') },
      { to: '/trial-balance', label: 'Trial Balance', hintText: 'Every ledger\'s Debit and Credit, as in Tally', icon: Sigma, visible: hasPermission('reports') },
      { to: '/balance-sheet', label: 'Balance Sheet', hintText: 'Liabilities and Assets as on a date, as in Tally', icon: Layers, visible: hasPermission('reports') },
      { to: '/pending', label: 'Pending', icon: CloudUpload, visible: canUsePending, badge: waiting, badgeTone: pending?.failed ? 'error' : 'warn' },
    ] },
    { title: 'Admin', items: [
      { to: '/audit-logs', label: 'Audit log', icon: ShieldCheck, visible: isAdmin() },
    ] },
  ];
  return groups.map((g) => ({ ...g, items: g.items.filter((i) => i.visible) })).filter((g) => g.items.length > 0);
}

export const Sidebar: React.FC<{ rail: boolean; onToggle: () => void }> = ({ rail, onToggle }) => {
  const groups = useMenuGroups();
  return (
    <aside className={`shrink-0 border-r border-border bg-surface ${rail ? 'w-[64px]' : 'w-[232px]'} transition-[width]`} data-testid="sidebar" data-rail={rail ? 'yes' : 'no'}>
      <nav aria-label="Main menu" className="sticky top-0 max-h-screen overflow-y-auto p-2.5 flex flex-col gap-0.5 text-sm">
        {groups.map((g, gi) => (
          <div key={g.title || 'home'} className={gi === 0 ? '' : 'mt-2'}>
            {g.title && !rail && <div className="px-2.5 pt-2 pb-1 text-3xs font-bold uppercase tracking-widest text-text-muted">{g.title}</div>}
            {g.title && rail && gi > 0 && <div className="mx-2 my-1.5 border-t border-border" />}
            {g.items.map((item) => {
              const I = item.icon;
              const hint = hintFor(item.to);
              return (
                <NavLink key={item.to} to={item.to} end={item.end} tabIndex={-1} aria-label={item.label} title={rail ? `${item.label}${item.hintText ? `: ${item.hintText}` : hint ? ` (${hint})` : ''}` : item.hintText}
                  className={({ isActive }) => `relative flex items-center gap-2.5 rounded-lg px-2.5 py-2 font-medium transition-colors ${rail ? 'justify-center' : ''} ${
                    isActive ? 'bg-primary/10 text-primary font-bold' : 'text-text hover:bg-surface-raised'}`}>
                  <I className="w-[18px] h-[18px] shrink-0" />
                  {!rail && <span className="flex-1 min-w-0 truncate">{item.label}</span>}
                  {!rail && hint && /^F\d/.test(hint) && !item.badge && <Kbd>{hint}</Kbd>}   {/* only the F-keys of the four entry screens: the Alt+number keys are in the help list (Ctrl+/) */}
                  {!!item.badge && (
                    <span className={`${rail ? 'absolute top-0.5 right-1' : ''} min-w-[1.25rem] px-1.5 py-0.5 rounded-full text-3xs font-bold text-center ${item.badgeTone === 'error' ? 'bg-error text-white' : 'bg-warn text-white'}`}>
                      {item.badge}
                    </span>
                  )}
                </NavLink>
              );
            })}
          </div>
        ))}
        <button type="button" onClick={onToggle} tabIndex={-1} aria-label={rail ? 'Open the menu' : 'Collapse the menu'}
          className={`mt-3 flex items-center gap-2 rounded-lg border border-border px-2.5 py-1.5 text-xs font-semibold text-text-muted hover:text-text hover:bg-surface-raised ${rail ? 'justify-center' : ''}`}>
          {rail ? <ChevronsRight className="w-4 h-4" /> : <><ChevronsLeft className="w-4 h-4" /> Collapse menu</>}
        </button>
      </nav>
    </aside>
  );
};
