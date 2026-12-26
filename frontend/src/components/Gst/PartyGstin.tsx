import React, { useEffect, useState } from 'react';
import { api } from '../../services/api';
import { useToast } from '../../context/ToastContext';
import { cleanGstin, gstinProblem } from '../../utils/gstin';

interface Props {
  company: string;
  party: string;                       // the existing ledger's name, or the new name typed
  exists: boolean;                     // the ledger is already in Tally
  saved: string;                       // its number in Tally ('' for none)
  value: string;                       // what is typed for a NEW party (sent with the bill / invoice)
  onChange: (v: string) => void;
  onSaved: () => void;                 // re-read the numbers from Tally
}

/** The GST number of a vendor or customer. A new party's is saved with the voucher; an existing one's at once. */
export const PartyGstin: React.FC<Props> = ({ company, party, exists, saved, value, onChange, onSaved }) => {
  const { success, error } = useToast();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { setEditing(false); }, [company, party]);

  if (!party.trim()) return null;
  const typed = exists ? draft : value;
  const problem = gstinProblem(typed);
  const save = async () => {
    setBusy(true);
    try {
      const res = await api.put('/masters/gstin', { company, party, gstin: cleanGstin(draft) });
      success('GST number', res.data.message);
      setEditing(false);
      onSaved();
    } catch (e: any) {
      const detail = e.response?.data?.detail;
      error('GST number not saved', typeof detail === 'string' ? detail : 'Could not save it in Tally.');
    } finally { setBusy(false); }
  };
  const box = (
    <input aria-label="GST number" value={typed} maxLength={20} autoComplete="off" placeholder="15 characters (optional)"
      onChange={(e) => (exists ? setDraft : onChange)(e.target.value.toUpperCase())}
      onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); if (exists && !problem && !busy) save(); } }}
      className={`w-full max-w-[16rem] bg-background border rounded px-3 py-2 text-xs font-mono text-text focus:outline-none ${problem ? 'border-error' : 'border-border focus:border-primary'}`} />
  );

  return (
    <div className="mt-1.5 text-xs" data-testid="party-gstin">
      {!exists ? (
        <label className="block space-y-1"><span className="text-text-muted">GST number of this new party</span>{box}</label>
      ) : editing ? (
        <div className="flex flex-wrap items-center gap-2">
          {box}
          <button type="button" onClick={save} disabled={busy || !!problem || cleanGstin(draft) === saved}
            className="px-3 py-1.5 rounded bg-primary text-white font-bold disabled:opacity-50">{busy ? 'Saving...' : 'Save'}</button>
          <button type="button" onClick={() => setEditing(false)} className="text-text-muted hover:text-text">Cancel</button>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-text-muted">GST number:</span>
          <span className={saved ? 'font-mono font-bold text-text' : 'text-text-muted'}>{saved || 'Not added'}</span>
          <button type="button" onClick={() => { setDraft(saved); setEditing(true); }} className="text-primary font-semibold hover:underline">
            {saved ? 'Change' : 'Add GST number'}
          </button>
        </div>
      )}
      {(editing || !exists) && problem && <p className="text-error mt-1" role="alert">{problem}</p>}
    </div>
  );
};
