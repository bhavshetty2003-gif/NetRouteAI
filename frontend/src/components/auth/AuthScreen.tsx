import React, { useCallback, useState } from 'react';
import { AuthShell, AuthSpinner } from './AuthUi';
import { LoginPage } from './LoginPage';
import { RegisterPage } from './RegisterPage';
import { ForgotPasswordPage } from './ForgotPasswordPage';
import type { AuthUser } from '../../utils/auth';

type Mode = 'login' | 'register' | 'forgot';

export interface GooglePending {
  pending_token: string;
  email: string;
  name: string;
}

interface AuthScreenProps {
  onAuthenticated: (user: AuthUser) => void;
  onClose: () => void;
}

export const AuthScreen: React.FC<AuthScreenProps> = ({ onAuthenticated, onClose }) => {
  const [mode, setMode] = useState<Mode>('login');
  const [googlePending, setGooglePending] = useState<GooglePending | null>(null);

  const goToRegister = useCallback((pending?: GooglePending | null) => {
    setGooglePending(pending ?? null);
    setMode('register');
  }, []);

  const goToLogin = useCallback(() => {
    setGooglePending(null);
    setMode('login');
  }, []);

  return (
    <div
      className="fixed inset-0 bg-panel/85 backdrop-blur-md flex items-start sm:items-center justify-center p-4 z-50 animate-in fade-in duration-200 overflow-y-auto"
      role="dialog"
      aria-modal="true"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      {mode === 'login' && (
        <LoginPage
          onAuthenticated={onAuthenticated}
          onGoToRegister={goToRegister}
          onGoToForgot={() => setMode('forgot')}
          onClose={onClose}
        />
      )}

      {mode === 'register' && (
        <RegisterPage
          onAuthenticated={onAuthenticated}
          onGoToLogin={goToLogin}
          onGoToForgot={() => setMode('forgot')}
          onGoToRegister={goToRegister}
          onClose={onClose}
          googlePending={googlePending}
        />
      )}

      {mode === 'forgot' && <ForgotPasswordPage onGoToLogin={goToLogin} onClose={onClose} />}
    </div>
  );
};

export const AuthLoading: React.FC = () => (
  <div className="min-h-screen bg-base text-ink flex items-center justify-center p-4 bg-grid-pattern">
    <div className="w-full max-w-md bg-panel border border-line rounded-2xl shadow-2xl p-6 space-y-5">
      <AuthShell title="NetRouteAI" subtitle="Checking your session...">
        <div className="py-6">
          <AuthSpinner label="Loading your account" />
        </div>
      </AuthShell>
    </div>
  </div>
);