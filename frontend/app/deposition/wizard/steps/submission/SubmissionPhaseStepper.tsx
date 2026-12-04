'use client';

import { useEffect, useState } from 'react';
import { Icon } from '@czi-sds/components';
import { Box, ButtonBase, CircularProgress, Typography } from '@mui/material';

import { isActiveJobPhase, type PhaseStatus } from '../../../submitPhases';
import type { DatasetJob, JobValidation, SyncProgress, SyncSummary } from '../../../types';
import { EmptyCircle, pluralWarnings, toPct } from './panelPresentation';

const SYNC_TIMER_INTERVAL_MS = 1000;

function SyncTiming({ job }: { job: DatasetJob | null | undefined }) {
  const [now, setNow] = useState(() => Date.now());
  const syncEnd = job?.sync_progress?.completed_at;
  const active = isActiveJobPhase(job?.state, 'prep') && !syncEnd;
  const start = job?.started_at ? Date.parse(job.started_at) : NaN;
  const end =
    syncEnd ?? job?.prep_completed_at ?? (job?.state === 'failed' && !job.push_slurm_job_id ? job.completed_at : null);

  useEffect(() => {
    if (!active || !Number.isFinite(start)) return;
    const timer = setInterval(() => setNow(Date.now()), SYNC_TIMER_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [active, start]);

  let finish = NaN;
  if (end) finish = Date.parse(end);
  else if (active) finish = now;
  if (!Number.isFinite(start) || !Number.isFinite(finish)) return null;
  const seconds = Math.max(0, Math.floor((finish - start) / 1000));
  const minutes = Math.floor(seconds / 60);
  let label = 'Stopped after';
  if (active) label = 'Elapsed';
  else if (syncEnd || job?.prep_completed_at) label = 'Completed in';
  return (
    <span title="Includes time waiting in the cluster queue">
      {' '}
      · {label}: {minutes}m {seconds % 60}s
    </span>
  );
}

function syncSub(status: PhaseStatus, progress?: SyncProgress | null, summary?: SyncSummary | null): string {
  if (status === 'active') {
    if (!progress) return 'In progress';
    if (progress.total <= 0) return 'In progress';
    const base = `${toPct(progress.done, progress.total)}%`;
    return progress.eta ? `${base} · ETA ${progress.eta}` : base;
  }
  if (status === 'done') return summary ? `Complete · ${summary.objects.toLocaleString()} objects` : 'Complete';
  if (status === 'error') return 'Failed';
  return 'Not started';
}

function validationSub(status: PhaseStatus, validation?: JobValidation | null): string {
  if (status === 'active') return 'Validation running…';
  const seconds = validation?.duration_seconds;
  const duration = seconds != null ? ` · ${Math.floor(seconds / 60)}m ${seconds % 60}s` : '';
  if (status === 'warning' && validation) return `Passed · ${pluralWarnings(validation.warnings.length)}${duration}`;
  if (status === 'done') return `Passed${duration}`;
  if (status === 'error') return `Issues found${duration}`;
  return validation?.status === 'unavailable' ? 'Unavailable' : 'Not run';
}

const PUSH_SUB: Record<Exclude<PhaseStatus, 'warning'>, string> = {
  idle: 'Waiting on submit',
  active: 'Upload job in progress',
  done: 'Complete',
  error: 'Failed',
};

function PhaseIcon({ status }: { status: PhaseStatus }) {
  if (status === 'active') return <CircularProgress size={18} />;
  if (status === 'done') return <Icon sdsIcon="CheckCircle" sdsSize="s" color="green" />;
  if (status === 'warning') return <Icon sdsIcon="ExclamationMarkCircle" sdsSize="s" color="yellow" />;
  if (status === 'error') return <Icon sdsIcon="ExclamationMarkCircle" sdsSize="s" color="red" />;
  return <EmptyCircle size={16} />;
}

function PhaseTile({
  n,
  title,
  sub,
  status,
  active,
  onSelect,
}: {
  n: number;
  title: string;
  sub: React.ReactNode;
  status: PhaseStatus;
  active: boolean;
  onSelect: () => void;
}) {
  return (
    <ButtonBase
      onClick={onSelect}
      aria-pressed={active}
      sx={{
        flex: 1,
        minWidth: 0,
        p: 2,
        // Divider only when tiles sit in a row; stacked (xs) it would be a stray right edge.
        borderRight: (theme) => ({
          xs: 'none',
          sm: n < 3 ? `1px solid ${theme.palette.divider}` : 'none',
        }),
        textAlign: 'left',
        '&.Mui-focusVisible': { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: -2 },
        display: 'flex',
        gap: 1.5,
        alignItems: 'flex-start',
        borderBottom: '2px solid',
        borderBottomColor: active ? 'primary.main' : 'transparent',
      }}
    >
      <PhaseIcon status={status} />
      <Box>
        <Typography variant="body2" sx={{ fontWeight: 700 }}>
          {n} · {title}
        </Typography>
        <Typography
          variant="caption"
          color={
            {
              done: 'success.dark',
              warning: 'warning.dark',
              error: 'error.main',
              idle: 'text.secondary',
              active: 'primary.main',
            }[status]
          }
        >
          {sub}
        </Typography>
      </Box>
    </ButtonBase>
  );
}

export type SubmissionPhaseNumber = 1 | 2 | 3;

export function SubmissionPhaseStepper({
  job,
  sync,
  validation,
  pushed,
  focus,
  onSelect,
}: {
  job: DatasetJob | null | undefined;
  sync: PhaseStatus;
  validation: PhaseStatus;
  pushed: Exclude<PhaseStatus, 'warning'>;
  focus: SubmissionPhaseNumber;
  onSelect: (phase: SubmissionPhaseNumber) => void;
}) {
  const state = job?.state;
  const progress = job?.sync_progress;
  const summary = job?.sync_summary;

  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: { xs: 'column', sm: 'row' },
        border: '1px solid',
        borderColor: 'divider',
        borderRadius: 2,
        bgcolor: 'background.paper',
        overflow: 'hidden',
      }}
    >
      <PhaseTile
        n={1}
        title="Sync on cluster"
        status={sync}
        active={focus === 1}
        onSelect={() => onSelect(1)}
        sub={
          <>
            {state === 'prep_submitted' ? 'Waiting in queue' : syncSub(sync, progress, summary)}
            <SyncTiming job={job} />
          </>
        }
      />
      <PhaseTile
        n={2}
        title="Pre-flight validation"
        status={validation}
        active={focus === 2}
        onSelect={() => onSelect(2)}
        sub={validationSub(validation, job?.validation)}
      />
      <PhaseTile
        n={3}
        title="Push to S3"
        status={pushed}
        active={focus === 3}
        onSelect={() => onSelect(3)}
        sub={state === 'push_submitted' ? 'Waiting in queue' : PUSH_SUB[pushed]}
      />
    </Box>
  );
}
