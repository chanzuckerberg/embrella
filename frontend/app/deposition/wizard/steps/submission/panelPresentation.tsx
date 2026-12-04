import { Box } from '@mui/material';
import type { SyncSummary } from '../../../types';

export const DETAIL_CARD_SX = {
  border: '1px solid',
  borderColor: 'divider',
  borderRadius: '8px',
  bgcolor: 'background.paper',
  p: { xs: '20px', lg: '28px' },
  minWidth: 0,
};

export const PHASE_CARD_SX = {
  ...DETAIL_CARD_SX,
  height: 'var(--submission-panel-height)',
  overflow: 'auto',
  '&:focus-visible': { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: -2 },
};

export function toPct(done: number, total: number): number {
  return total > 0 ? Math.min(100, Math.max(0, Math.round((done / total) * 100))) : 0;
}

export function summaryLine(s: SyncSummary): string {
  return [`${s.objects.toLocaleString()} objects`, s.size, s.duration].filter(Boolean).join(' · ');
}

export function EmptyCircle({ color = 'text.disabled', size = 20 }: { color?: string; size?: number }) {
  return (
    <Box
      sx={{ width: size, height: size, flexShrink: 0, borderRadius: '50%', border: '2px solid', borderColor: color }}
    />
  );
}

export function pluralWarnings(n: number): string {
  return `${n} warning${n === 1 ? '' : 's'}`;
}
