import React, { useEffect } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Lock } from 'lucide-react';
import api from '../../services/api';
import { useAuth } from '../../context/AuthContext';

export const LICENCE_EVENT = 'tallyflow_licence_required';

/** TallyFlow works only with a licensed TallyPrime: in Educational mode this screen replaces the whole app. */
export const LicenceGate: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { logout } = useAuth();
  const q = useQuery<{ blocked: boolean; message: string }>({
    queryKey: ['tally-licence'],
    queryFn: async () => (await api.get('/licence')).data,
    refetchInterval: 60000,
    staleTime: 0,
  });
  const { refetch } = q;
  useEffect(() => {
    const again = () => { refetch(); };
    window.addEventListener(LICENCE_EVENT, again);
    return () => window.removeEventListener(LICENCE_EVENT, again);
  }, [refetch]);

  if (q.isLoading) {
    return <div className="min-h-screen flex items-center justify-center bg-background text-sm text-text-muted">Checking the TallyPrime licence...</div>;
  }
  if (!q.data?.blocked) return <>{children}</>;
  return (
    <div className="min-h-screen flex items-center justify-center bg-background p-4">
      <div role="alert" className="max-w-md w-full rounded-xl border border-border bg-surface p-8 text-center">
        <Lock className="w-10 h-10 mx-auto text-warn" />
        <h1 className="mt-4 text-lg font-bold text-text">Licensed TallyPrime required</h1>
        <p className="mt-2 text-sm text-text-muted">{q.data.message}</p>
        <div className="mt-6 flex justify-center gap-3">
          <button type="button" onClick={() => refetch()} disabled={q.isFetching}
            className="px-5 py-2.5 rounded-lg bg-primary hover:bg-primary-hover text-white text-sm font-bold disabled:opacity-50">
            {q.isFetching ? 'Checking...' : 'Check again'}</button>
          <button type="button" onClick={() => logout()}
            className="px-5 py-2.5 rounded-lg border border-border text-sm font-bold text-text hover:bg-surface-raised">Sign out</button>
        </div>
      </div>
    </div>
  );
};
