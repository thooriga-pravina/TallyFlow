import axios, { AxiosError, InternalAxiosRequestConfig } from 'axios';
import { showGlobalToast } from '../context/ToastContext';

export const API_BASE_URL = '/api';

export const api = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
  timeout: 30000,
});

// Request Interceptor: Attach JWT Token & Normalize Path
api.interceptors.request.use(
  (config: InternalAxiosRequestConfig) => {
    if (config.url && config.url.startsWith('/api/')) {
      config.url = config.url.substring(4);
    }
    const token = sessionStorage.getItem('tallyflow_token') || localStorage.getItem('tallyflow_token');
    if (token && config.headers) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

// Response Interceptor: 401 Unauthorized handling & Toast Alerts
api.interceptors.response.use(
  (response) => response,
  (error: AxiosError<{ detail?: string }>) => {
    if (error.response) {
      const status = error.response.status;
      const raw: any = error.response.data?.detail;
      // TallyPrime is in Educational mode: the licence screen takes over (no pop-up)
      if (raw && typeof raw === 'object' && raw.code === 'tally_edu') {
        window.dispatchEvent(new Event('tallyflow_licence_required'));
        return Promise.reject(error);
      }
      // Structured errors that a screen handles itself (e.g. duplicate bill: "post anyway?")
      if (raw && typeof raw === 'object' && (raw.code === 'duplicate_bill' || raw.code === 'cash_limit')) {
        return Promise.reject(error);
      }
      const detail = (raw && typeof raw === 'object' ? raw.message : raw) || error.message || 'An unexpected error occurred';

      if (status === 401) {
        // Clear auth state
        sessionStorage.removeItem('tallyflow_token');
        sessionStorage.removeItem('tallyflow_user');
        localStorage.removeItem('tallyflow_token');
        localStorage.removeItem('tallyflow_user');
        // Dispatch custom logout event for AuthContext to pick up immediately
        window.dispatchEvent(new Event('tallyflow_auth_expired'));
        showGlobalToast('error', 'Session Expired', 'Please sign in again to continue.');
      } else if (status === 403) {
        showGlobalToast('error', 'Access Denied', detail);
      } else if (status === 429) {
        showGlobalToast('error', 'Account Locked', detail);
      } else if (status === 503) {
        showGlobalToast('error', 'Tally Prime Offline', detail);
      } else if (status >= 400 && status < 500) {
        showGlobalToast('error', 'Validation Notice', detail);
      } else {
        showGlobalToast('error', 'Server Error', detail);
      }
    } else {
      showGlobalToast('error', 'Network Failure', 'Could not establish connection to TallyFlow API.');
    }

    return Promise.reject(error);
  }
);

export default api;

