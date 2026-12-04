'use client';

import { useCallback, useState } from 'react';
import { Button } from '@czi-sds/components';
import { Alert, Box, Stack, Typography } from '@mui/material';
import { ConfirmDialog } from '@app/common/components/Forms/ConfirmDialog';

import { useDatasetLogs } from '../../hooks/useDatasetLogs';
import { useTomogramSelectionCounts } from '../../hooks/useSources';
import { useSubmitFlow } from '../../hooks/useSubmitFlow';
import { canUpload, isActiveJobPhase, submissionPhases, type SubmitPhase } from '../../submitPhases';
import type { StepProps } from '../wizardTypes';
import { SubmissionLogPanel } from './SubmissionLogPanel';
import { DETAIL_CARD_SX } from './submission/panelPresentation';
import { SubmissionPhaseStepper, type SubmissionPhaseNumber } from './submission/SubmissionPhaseStepper';
import { SyncDetails } from './submission/SyncDetails';
import { UploadDetails } from './submission/UploadDetails';
import { ValidationDetails } from './submission/ValidationDetails';

export function SubmitStep({ dataset, readOnly }: StepProps) {
  const {
    submit,
    push,
    cancel: cancelUpload,
    reserveIds,
    restartSyncer,
  } = useSubmitFlow(dataset.id, dataset.deposition);
  // A failed reservation leaves a draft with no ID; it can't be submitted until one is reserved.
  const missingIds = dataset.dataset_id == null || dataset.deposition_id == null;
  const [cancelJobId, setCancelJobId] = useState<string | null>(null);
  const [selection, setSelection] = useState<{ datasetId: number; phase: SubmissionPhaseNumber } | null>(null);

  const job = dataset.job;
  const state = job?.state;
  const { sync, pushed, validation, focus: defaultFocus } = submissionPhases(job);
  const focus = selection?.datasetId === dataset.id ? selection.phase : defaultFocus;
  const logPhase: SubmitPhase = focus === 3 ? 'push' : 'prep';
  const logActive = isActiveJobPhase(state, logPhase);
  const logs = useDatasetLogs(dataset.id, { state, phase: logPhase, enabled: !!job && dataset.is_owner !== false });

  const { mutate: prepare, reset: resetSubmit } = submit;
  const { reset: resetPush } = push;
  const runSync = useCallback(() => {
    setSelection(null);
    resetSubmit();
    resetPush();
    prepare();
  }, [prepare, resetSubmit, resetPush]);
  const runPush = () => {
    setSelection(null);
    push.reset();
    submit.reset();
    push.mutate();
  };

  const tomograms = useTomogramSelectionCounts(dataset);
  const canPush = canUpload(job);
  const actionPending = submit.isPending || push.isPending || cancelUpload.isPending;
  const uploadActive = isActiveJobPhase(state, 'push');
  const cancellationRequested = cancelUpload.isSuccess && cancelUpload.variables === job?.push_slurm_job_id;

  const actionError = (submit.error as Error | null)?.message || (push.error as Error | null)?.message;
  const errorMessage =
    actionError || (state === 'failed' ? job?.error_message || 'Submission failed. You can try again.' : null);

  const retryLabel = pushed === 'error' ? 'Restart preparation' : 'Retry sync';

  const sessionCount = dataset.session_count ?? dataset.sessions?.length ?? 0;
  const datasetLabel = dataset.dataset_id ? `${dataset.title} (#${dataset.dataset_id})` : dataset.title;

  return (
    <Stack spacing={{ xs: '16px', lg: '24px' }} useFlexGap sx={{ '@media (max-height: 800px)': { gap: '12px' } }}>
      {/* Review summary */}
      <Box>
        <Typography variant="subtitle1" sx={{ fontWeight: 700 }}>
          {datasetLabel}
        </Typography>
        <Typography variant="body2" color="text.secondary">
          {sessionCount} imaging session{sessionCount === 1 ? '' : 's'}
        </Typography>
      </Box>

      <SubmissionPhaseStepper
        job={job}
        sync={sync}
        validation={validation}
        pushed={pushed}
        focus={focus}
        onSelect={(phase) => setSelection({ datasetId: dataset.id, phase })}
      />

      <Box
        sx={{
          display: 'grid',
          gridTemplateColumns: { xs: 'minmax(0, 1fr)', md: 'minmax(0, 1.2fr) minmax(0, 1fr)' },
          gap: { xs: '16px', lg: '24px' },
          alignItems: 'start',
          '--submission-panel-height': 'clamp(280px, 40dvh, 480px)',
          '@media (max-height: 800px)': {
            gap: '16px',
            '--submission-panel-height': 'clamp(240px, 38dvh, 320px)',
          },
        }}
      >
        {/* Left: phase detail + actions */}
        <Stack spacing="16px" sx={{ minWidth: 0 }}>
          {focus === 1 && <SyncDetails dataset={dataset} sync={sync} tomograms={tomograms} />}
          {focus === 2 && (
            <ValidationDetails
              sync={sync}
              validation={validation}
              summary={job?.sync_summary}
              result={job?.validation}
            />
          )}
          {focus === 3 && (
            <UploadDetails
              job={job}
              pushed={pushed}
              readOnly={readOnly}
              actionPending={actionPending}
              cancellationRequested={cancellationRequested}
              onCancel={() => {
                cancelUpload.reset();
                setCancelJobId(job?.push_slurm_job_id ?? null);
              }}
            />
          )}

          {!readOnly && missingIds && (
            <Box sx={DETAIL_CARD_SX}>
              <Alert severity="warning" sx={{ mb: '16px' }}>
                This draft has no reserved ID yet, so it can&apos;t be submitted. Reserve one to continue.
              </Alert>
              <Button
                sdsType="primary"
                sdsStyle="solid"
                disabled={reserveIds.isPending}
                onClick={() => reserveIds.mutate()}
              >
                {reserveIds.isPending ? 'Reserving…' : 'Reserve ID'}
              </Button>
              {reserveIds.isError && (
                <Alert severity="error" sx={{ mt: '16px' }}>
                  {(reserveIds.error as Error).message}
                </Alert>
              )}
            </Box>
          )}
          {!readOnly && !missingIds && sync === 'idle' && !submit.isError && (
            <Box>
              <Button sdsType="primary" sdsStyle="solid" disabled={submit.isPending} onClick={runSync}>
                {submit.isPending ? 'Starting…' : 'Start preparation'}
              </Button>
            </Box>
          )}
          {!readOnly && state === 'prep_completed' && (
            <Box sx={DETAIL_CARD_SX}>
              {!canPush && (
                <Alert severity="warning" sx={{ mb: '16px' }}>
                  Validation must pass before upload. Prepare again, or edit metadata to fix the issues.
                </Alert>
              )}
              <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: '12px' }}>
                <Button sdsType="primary" sdsStyle="solid" disabled={actionPending || !canPush} onClick={runPush}>
                  {push.isPending ? 'Starting upload…' : 'Upload to S3'}
                </Button>
                <Button sdsType="secondary" sdsStyle="solid" disabled={actionPending} onClick={runSync}>
                  Prepare again
                </Button>
              </Box>
            </Box>
          )}
          {!readOnly && (state === 'failed' || (submit.isError && !isActiveJobPhase(state))) && (
            <Box>
              {pushed === 'error' && (
                <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1.5 }}>
                  Restart preparation and validation before uploading again.
                </Typography>
              )}
              <Button sdsType="primary" sdsStyle="solid" disabled={actionPending} onClick={runSync}>
                {submit.isPending ? 'Retrying…' : retryLabel}
              </Button>
            </Box>
          )}

          {errorMessage && (
            <Alert severity="error" sx={{ whiteSpace: 'pre-line' }}>
              {errorMessage}
            </Alert>
          )}
        </Stack>

        {/* Right: live log */}
        <Stack spacing="16px" sx={{ minWidth: 0 }}>
          <SubmissionLogPanel
            data={logs.data}
            active={logActive}
            phase={logPhase}
            restricted={dataset.is_owner === false}
          />
          {isActiveJobPhase(state) && (
            <Stack spacing="12px">
              <Alert
                severity="info"
                sx={{ p: '16px 20px', border: '1px solid', borderColor: 'divider', borderRadius: '8px' }}
              >
                You can close this tab. The running cluster job will continue; return to My Submissions to check its
                status.
              </Alert>
              {!readOnly && (
                <Box>
                  <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
                    Restart the status check.
                  </Typography>
                  <Button
                    sdsType="secondary"
                    sdsStyle="outline"
                    disabled={restartSyncer.isPending}
                    onClick={() => restartSyncer.mutate()}
                  >
                    {restartSyncer.isPending ? 'Restarting…' : 'Restart syncer'}
                  </Button>
                  {restartSyncer.isError && (
                    <Alert severity="error" sx={{ mt: '12px' }}>
                      {(restartSyncer.error as Error).message}
                    </Alert>
                  )}
                </Box>
              )}
            </Stack>
          )}
        </Stack>
      </Box>
      <ConfirmDialog
        open={!readOnly && uploadActive && cancelJobId !== null && cancelJobId === job?.push_slurm_job_id}
        onClose={() => {
          if (!cancelUpload.isPending) setCancelJobId(null);
        }}
        onConfirm={() => {
          if (cancelJobId) cancelUpload.mutate(cancelJobId, { onSuccess: () => setCancelJobId(null) });
        }}
        title="Cancel upload?"
        heading="Stop this upload"
        body="The cluster upload job will be cancelled. Files already uploaded to S3 will remain."
        confirmText="Cancel upload"
        submittingText="Cancelling…"
        cancelText="Keep uploading"
        isSubmitting={cancelUpload.isPending}
        error={cancelUpload.error?.message}
      />
    </Stack>
  );
}
