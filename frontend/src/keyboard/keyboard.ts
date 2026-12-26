/**
 * Tally-style keyboard navigation.
 *
 * - Enter moves to the next field, Shift+Enter to the previous one. On the last
 *   field Enter moves to the Save/Post button (so nothing posts by accident);
 *   Enter on that button then submits.
 * - Components with their own Enter behaviour (open dropdowns) mark the input
 *   with aria-expanded="true" or call preventDefault(); this module then
 *   leaves the key alone.
 */

export interface NavShortcut {
  to: string;
  label: string;
  /** KeyboardEvent.key values that open this screen. */
  keys: { key: string; alt?: boolean }[];
  /** Short hint shown in the UI. */
  hint: string;
}

/** Screen shortcuts. F9/F5 follow Tally (F9 Purchase, F5 Payment). */
export const NAV_SHORTCUTS: NavShortcut[] = [
  { to: '/', label: 'Today (home)', keys: [{ key: 'h', alt: true }], hint: 'Alt+H' },
  { to: '/add-bill', label: 'Add Bill', keys: [{ key: 'F9' }, { key: '1', alt: true }], hint: 'F9' },
  { to: '/pay-bill', label: 'Pay Bill', keys: [{ key: 'F5' }, { key: '2', alt: true }], hint: 'F5' },
  { to: '/to-pay', label: 'What to Pay (unpaid bills)', keys: [{ key: '3', alt: true }], hint: 'Alt+3' },
  { to: '/suppliers', label: 'Supplier Statements', keys: [{ key: '4', alt: true }], hint: 'Alt+4' },
  { to: '/audit-logs', label: 'Audit Log', keys: [{ key: '5', alt: true }], hint: 'Alt+5' },
  { to: '/pending', label: 'Pending (saved offline)', keys: [{ key: '6', alt: true }], hint: 'Alt+6' },
  { to: '/reports', label: 'Bills & Payments Report', keys: [{ key: '7', alt: true }], hint: 'Alt+7' },
  { to: '/add-invoice', label: 'Add Invoice (Sales)', keys: [{ key: 'F8' }], hint: 'F8' },
  { to: '/receive-payment', label: 'Receive Payment (customers)', keys: [{ key: 'F6' }, { key: '8', alt: true }], hint: 'F6' },
  { to: '/contra', label: 'Contra (cash / bank)', keys: [{ key: 'F4' }], hint: 'F4' },
  { to: '/journal', label: 'Journal Entry (adjustments)', keys: [{ key: 'F7' }], hint: 'F7' },
  { to: '/unpaid-invoices', label: 'Unpaid Invoices', keys: [{ key: '9', alt: true }], hint: 'Alt+9' },
  { to: '/customers', label: 'Customer Statements', keys: [{ key: '0', alt: true }], hint: 'Alt+0' },
];

export const OTHER_SHORTCUTS: { keys: string; action: string }[] = [
  { keys: 'Enter', action: 'Next field (on the last field: go to the Save / Post button)' },
  { keys: 'Shift + Enter', action: 'Previous field' },
  { keys: '↑ / ↓', action: 'Move through suggestions in a list' },
  { keys: 'Enter (in a list)', action: 'Pick the highlighted suggestion' },
  { keys: 'Esc', action: 'Close a list or a dialog' },
  { keys: 'Ctrl + S  or  Ctrl + Enter', action: 'Save / post the current form' },
  { keys: 'Alt + H', action: 'Today: what needs you first' },
  { keys: 'Alt + 1 … 7', action: 'Suppliers: Add Bill, Pay Bill, Unpaid Bills, Statements; Audit Log, Pending, Reports' },
  { keys: 'Alt + 8 / 9 / 0 (or F6)', action: 'Customers: Receive Payment, Unpaid Invoices, Customer Statements (F8: Add Invoice, F7: Journal)' },
  { keys: 'Ctrl + /', action: 'Show this list' },
];

const FIELD_SELECTOR = [
  'input:not([type="hidden"]):not([disabled]):not([readonly])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  'button[type="submit"]:not([disabled])',
  '[data-enter-stop]',
].join(',');

function isVisible(el: HTMLElement): boolean {
  return el.offsetParent !== null || el.getClientRects().length > 0;
}

/** Fields of the form / dialog / page that contains `el`, in visual (DOM) order. */
export function fieldsAround(el: HTMLElement): HTMLElement[] {
  const scope =
    (el.closest('form') as HTMLElement | null) ||
    (el.closest('[role="dialog"]') as HTMLElement | null) ||
    (el.closest('main') as HTMLElement | null) ||
    document.body;
  return Array.from(scope.querySelectorAll<HTMLElement>(FIELD_SELECTOR)).filter(
    (f) => f.tabIndex !== -1 && isVisible(f),
  );
}

/** Move focus to the next (or previous) field. Returns false if there is none. */
export function focusSibling(el: HTMLElement, direction: 1 | -1): boolean {
  const fields = fieldsAround(el);
  const i = fields.indexOf(el);
  const next = fields[i + direction];
  if (!next) return false;
  next.focus();
  if (next instanceof HTMLInputElement && ['text', 'search', 'number', 'tel', 'email', ''].includes(next.type)) {
    next.select();
  }
  return true;
}

/** Enter / Shift+Enter handler, installed once on document. */
export function handleEnterKey(e: KeyboardEvent): void {
  if (e.key !== 'Enter' || e.defaultPrevented || e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
  const el = e.target as HTMLElement | null;
  if (!el) return;
  const tag = el.tagName;
  // Shift+Enter on a button would "click" it (e.g. post the bill): go back a field instead.
  if (tag === 'BUTTON' && e.shiftKey) {
    e.preventDefault();
    focusSibling(el, -1);
    return;
  }
  // Buttons/links keep their normal Enter (activate); textareas keep new lines.
  if (tag === 'BUTTON' || tag === 'A' || tag === 'TEXTAREA' || el.isContentEditable) return;
  if (tag !== 'INPUT' && tag !== 'SELECT') return;
  if (el.getAttribute('aria-expanded') === 'true') return; // open dropdown handles it
  const type = (el as HTMLInputElement).type;
  if (type === 'submit' || type === 'button' || type === 'file') return;

  e.preventDefault(); // never submit a form just because Enter was pressed in a field
  focusSibling(el, e.shiftKey ? -1 : 1);
}

/** Submit the form that has focus, or the first form on the page. */
export function submitActiveForm(): boolean {
  const active = document.activeElement as HTMLElement | null;
  const form =
    (active?.closest('form') as HTMLFormElement | null) ||
    (document.querySelector('[role="dialog"] form') as HTMLFormElement | null) ||
    (document.querySelector('main form') as HTMLFormElement | null);
  if (!form) return false;
  form.requestSubmit();
  return true;
}

/** Put the cursor in the first field of the page (used after switching screens). */
export function focusFirstField(root: ParentNode = document): void {
  const main = root.querySelector('main') || root;
  const first = Array.from(
    main.querySelectorAll<HTMLElement>(
      'input:not([type="hidden"]):not([disabled]):not([readonly]), select:not([disabled]), textarea:not([disabled])',
    ),
  ).find((f) => f.tabIndex !== -1 && isVisible(f));
  first?.focus();
}
