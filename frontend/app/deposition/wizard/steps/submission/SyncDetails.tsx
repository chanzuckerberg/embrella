import { Icon } from '@czi-sds/components';
import { Box, LinearProgress, Stack, Typography } from '@mui/material';

import type { PhaseStatus } from '../../../submitPhases';
import { groupSyncProgress } from '../../../syncProgressGroups';
import type { Dataset, SyncChecklistItem } from '../../../types';
import { EmptyCircle, PHASE_CARD_SX, summaryLine, toPct } from './panelPresentation';

const DEFAULT_SYNC_COMMAND = 'cryoetportalprep sync ./dataprep_config.yaml';

function syncProgressNote(status: PhaseStatus): string {
  if (status === 'idle') return 'Preparation has not started yet. Start it to sync this dataset on the cluster.';
  if (status === 'active') return 'Waiting for preparation progress.';
  return 'Detailed progress is unavailable for this preparation.';
}

function CommandBox({ text }: { text: string }) {
  return (
    <Box sx={{ bgcolor: 'grey.100', border: '1px solid', borderColor: 'divider', borderRadius: '6px', p: '12px 16px' }}>
      <Typography
        variant="body2"
        noWrap
        title={text}
        sx={{ fontFamily: 'monospace', display: 'block', lineHeight: 1.6 }}
      >
        {text}
      </Typography>
    </Box>
  );
}

function selectionRow(label: string, selected: number | undefined, total: number | undefined, syncComplete: boolean) {
  const n = selected?.toLocaleString() ?? '-';
  const complete = syncComplete && selected != null && selected > 0;
  const count = `${n} / ${total?.toLocaleString() ?? '-'} selected`;
  return {
    label,
    count,
    description: `${label}: ${count}, ${complete ? 'complete' : 'incomplete'}`,
    complete,
  };
}

function SyncChecklist({
  items,
  selectedAnnotations,
  totalAnnotations,
  selectedTomograms,
  totalTomograms,
  syncComplete,
}: {
  items: SyncChecklistItem[];
  selectedAnnotations: number;
  totalAnnotations: number;
  selectedTomograms: number | undefined;
  totalTomograms: number | undefined;
  syncComplete: boolean;
}) {
  const rows = groupSyncProgress(items).map((item) => {
    if (item.label === 'Symlink tomograms') {
      return selectionRow(item.label, selectedTomograms, totalTomograms, syncComplete);
    }
    if (item.label === 'Deposit annotations') {
      return selectionRow(item.label, selectedAnnotations, totalAnnotations, syncComplete);
    }
    const complete = item.total > 0 && item.done >= item.total;
    let count = `${item.done.toLocaleString()} / ${item.total.toLocaleString()}`;
    if (item.label === 'Symlink tiltseries' && syncComplete && item.done < item.total) count += ' · unavailable';
    return {
      label: item.label,
      count,
      description: `${item.label}: ${item.done} of ${item.total}, ${complete ? 'complete' : 'incomplete'}`,
      complete,
    };
  });
  return (
    <Stack
      role="list"
      aria-label="Sync progress by group"
      sx={{ mt: '20px', border: '1px solid', borderColor: 'divider', borderRadius: '6px', overflow: 'hidden' }}
    >
      {rows.map(({ label, count, description, complete }) => {
        return (
          <Box
            key={label}
            role="listitem"
            aria-label={description}
            sx={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: '16px',
              p: '12px 16px',
              minHeight: 48,
              '& + &': { borderTop: '1px solid', borderColor: 'divider' },
            }}
          >
            <Box sx={{ display: 'flex', alignItems: 'center', gap: '12px', minWidth: 0 }}>
              {complete ? (
                <Icon sdsIcon="CheckCircle" sdsSize="s" color="green" />
              ) : (
                <EmptyCircle color="primary.main" size={16} />
              )}
              <Typography variant="body2">{label}</Typography>
            </Box>
            <Typography
              variant="body2"
              sx={{
                color: complete ? 'success.main' : 'primary.main',
                fontVariantNumeric: 'tabular-nums',
                whiteSpace: 'nowrap',
              }}
            >
              {count}
            </Typography>
          </Box>
        );
      })}
    </Stack>
  );
}

export function SyncDetails({
  dataset,
  sync,
  tomograms,
}: {
  dataset: Dataset;
  sync: PhaseStatus;
  tomograms: { selected: number; total: number } | undefined;
}) {
  const job = dataset.job;
  const progress = job?.sync_progress;
  const summary = job?.sync_summary;
  const annotations = (dataset.sessions ?? []).flatMap((session) => session.annotations ?? []);
  const selectedAnnotations = annotations.filter((annotation) => annotation.is_selected).length;
  const totalAnnotations = annotations.length;

  return (
    <Box
      role="region"
      aria-label="Sync details"
      tabIndex={0}
      sx={{ ...PHASE_CARD_SX, height: 'auto', minHeight: 'var(--submission-panel-height)', p: '20px' }}
    >
      <Box sx={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '8px', mb: '20px' }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
          {sync === 'done' ? 'Local sync complete' : 'Local sync on cluster'}
        </Typography>
        {summary && sync === 'done' && (
          <Typography variant="body2" color="text.secondary">
            · {summaryLine(summary)}
          </Typography>
        )}
      </Box>
      <CommandBox text={job?.sync_command ?? DEFAULT_SYNC_COMMAND} />
      {progress && progress.total > 0 ? (
        <>
          <LinearProgress
            aria-label="Sync progress"
            variant="determinate"
            value={toPct(progress.done, progress.total)}
            sx={{ mt: '16px', height: 8, borderRadius: '6px' }}
          />
          <Box sx={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px', mt: '8px' }}>
            <Typography variant="body2" color="text.secondary">
              {progress.done.toLocaleString()} / {progress.total.toLocaleString()} objects
            </Typography>
            <Typography variant="body2" sx={{ color: 'primary.main', fontWeight: 700 }}>
              {toPct(progress.done, progress.total)}%{progress.eta && sync === 'active' ? ` · ETA ${progress.eta}` : ''}
            </Typography>
          </Box>
        </>
      ) : (
        <>
          {sync === 'active' && (
            <LinearProgress aria-label="Sync progress" sx={{ mt: '16px', height: 8, borderRadius: '6px' }} />
          )}
          <Typography variant="body2" color="text.secondary" sx={{ display: 'block', mt: '16px' }}>
            {syncProgressNote(sync)}
          </Typography>
        </>
      )}
      <SyncChecklist
        items={progress?.items ?? []}
        selectedAnnotations={selectedAnnotations}
        totalAnnotations={totalAnnotations}
        selectedTomograms={tomograms?.selected}
        totalTomograms={tomograms?.total}
        syncComplete={sync === 'done'}
      />
    </Box>
  );
}
