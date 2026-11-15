/**
 * The signed-in shell state that Sidebar, Header and Profile_Button read.
 */
import { createContext, useContext } from 'react';

export type ShellStatus = 'loading' | 'ready' | 'error';

export interface ShellValue {
  status: ShellStatus;
  email: string;
  /** The Display_Name to show (Req 20.3, 6.10). */
  displayName: string;
  displayNameStored: boolean;
  environment: string | null;
  /** Studio and Admin item ids the server allows. Empty while loading or after an error. */
  allowed: readonly string[];
  latestRunId: string | null;
  /** Shows a Display_Name saved on the server, without a reload (Req 20.2). Set by the Dashboard_Shell only. */
  renameDisplayName?: (name: string) => void;
}

export const ShellContext = createContext<ShellValue | null>(null);

export function useShell(): ShellValue {
  const value = useContext(ShellContext);
  if (value === null) throw new Error('useShell must be used inside the Dashboard_Shell');
  return value;
}
