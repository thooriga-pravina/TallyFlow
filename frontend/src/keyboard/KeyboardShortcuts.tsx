import React, { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation, useNavigate } from 'react-router-dom';
import { Keyboard, X } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import type { Permission } from '../types';
import { NAV_SHORTCUTS, OTHER_SHORTCUTS, focusFirstField, submitActiveForm } from './keyboard';

const PERMISSION_FOR: Record<string, Permission | null> = {
  '/add-bill': 'add_bill',
  '/pay-bill': 'pay_bill',
  '/to-pay': 'unpaid_bills',
  '/suppliers': 'all_suppliers',
  '/audit-logs': null, // admin only
  '/pending': 'pending',
  '/reports': 'reports',
  '/add-invoice': 'add_invoice',
  '/receive-payment': 'receive_payment',
  '/journal': 'journal',
  '/contra': 'pay_bill',
  '/unpaid-invoices': 'customers',
  '/customers': 'customers',
};

export const Kbd: React.FC<{ children: React.ReactNode; className?: string }> = ({ children, className = '' }) => (
  <kbd
    className={`inline-flex items-center px-1.5 py-0.5 rounded border border-border bg-surface-raised font-mono text-3xs font-semibold text-text-muted ${className}`}
  >
    {children}
  </kbd>
);

/**
 * App-wide shortcuts (mounted once inside the logged-in layout):
 * F9 / F5 / F6 / Alt+0..9 switch screens, Ctrl+S or Ctrl+Enter save the current
 * form, Esc closes the top dialog, Ctrl+/ shows the shortcut list.
 * The cursor is placed in the first field whenever the screen changes.
 */
export const KeyboardShortcuts: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { hasPermission, isAdmin } = useAuth();
  const [helpOpen, setHelpOpen] = useState(false);
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  useEffect(() => { setSlot(document.getElementById('shortcuts-slot')); }, []);

  const allowed = (to: string) => {
    const perm = PERMISSION_FOR[to];
    return perm === null ? isAdmin() : hasPermission(perm);
  };

  // Cursor in the first field after every screen change (like Tally).
  useEffect(() => {
    const t = window.setTimeout(() => {
      if (!document.querySelector('[role="dialog"]')) focusFirstField();
    }, 150);
    return () => window.clearTimeout(t);
  }, [location.pathname]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing) return;

      // Esc: close the top-most dialog
      if (e.key === 'Escape') {
        if (helpOpen) {
          setHelpOpen(false);
          e.preventDefault();
          return;
        }
        const dialogs = document.querySelectorAll<HTMLElement>('[role="dialog"]');
        const top = dialogs[dialogs.length - 1];
        const close = top?.querySelector<HTMLElement>('[data-dialog-close]');
        if (close) {
          close.click();
          e.preventDefault();
        }
        return;
      }

      // Ctrl+/ : shortcut list
      if ((e.ctrlKey || e.metaKey) && e.key === '/') {
        setHelpOpen((v) => !v);
        e.preventDefault();
        return;
      }

      // Ctrl+S / Ctrl+Enter: save the current form
      if ((e.ctrlKey || e.metaKey) && (e.key === 's' || e.key === 'S' || e.key === 'Enter')) {
        if (submitActiveForm()) e.preventDefault();
        return;
      }

      // Screen shortcuts (not while a dialog is open)
      if (document.querySelector('[role="dialog"]') || e.ctrlKey || e.metaKey) return;
      for (const s of NAV_SHORTCUTS) {
        if (s.keys.some((k) => k.key === e.key && !!k.alt === e.altKey && !e.shiftKey)) {
          e.preventDefault(); // F5 would otherwise reload the page
          if (allowed(s.to)) navigate(s.to);
          return;
        }
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  });

  return (
    <>
      {(() => {
        const button = (
          <button
            type="button"
            onClick={() => setHelpOpen(true)}
            className={`${slot ? '' : 'fixed bottom-10 right-4 z-30 shadow-sm backdrop-blur bg-surface/90 '}flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-border text-2xs text-text-muted hover:text-text`}
            title="Keyboard shortcuts (Ctrl+/)"
            tabIndex={-1}
          >
            <Keyboard className="w-3.5 h-3.5" /> Shortcuts <Kbd>Ctrl+/</Kbd>
          </button>
        );
        return slot ? createPortal(button, slot) : button;
      })()}

      {helpOpen && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/60 p-4"
          role="dialog"
          aria-modal="true"
          aria-label="Keyboard shortcuts"
          onClick={() => setHelpOpen(false)}
        >
          <div
            className="w-full max-w-xl bg-surface border border-border rounded-lg shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between px-4 py-3 border-b border-border">
              <div className="flex items-center gap-2 font-bold text-sm text-text">
                <Keyboard className="w-4 h-4 text-primary" /> Keyboard shortcuts
              </div>
              <button data-dialog-close onClick={() => setHelpOpen(false)} className="p-1 text-text-muted hover:text-text" aria-label="Close">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-4 grid gap-4 sm:grid-cols-2">
              <div>
                <div className="text-2xs font-bold uppercase tracking-wider text-text-muted mb-2">Screens</div>
                <ul className="space-y-1.5">
                  {NAV_SHORTCUTS.map((s) => (
                    <li key={s.to} className="flex items-center justify-between gap-3 text-xs text-text">
                      <span>{s.label}</span>
                      <span className="flex gap-1">
                        {s.keys.map((k) => (
                          <Kbd key={k.key + k.alt}>{k.alt ? `Alt+${k.key}` : k.key}</Kbd>
                        ))}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
              <div>
                <div className="text-2xs font-bold uppercase tracking-wider text-text-muted mb-2">In forms</div>
                <ul className="space-y-1.5">
                  {OTHER_SHORTCUTS.filter((o) => !o.keys.startsWith('Alt')).map((o) => (
                    <li key={o.keys} className="text-xs text-text">
                      <Kbd className="mr-2">{o.keys}</Kbd>
                      <span className="text-text-muted">{o.action}</span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  );
};
