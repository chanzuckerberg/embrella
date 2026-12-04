import { Button, Icon } from '@czi-sds/components';
import { Alert, Box, LinearProgress, Typography } from '@mui/material';
import { formatBinaryBytes } from '@app/common/utils/format';

import { isActiveJobPhase, type PhaseStatus } from '../../../submitPhases';
import type { DatasetJob, JobState } from '../../../types';
import { PHASE_CARD_SX, toPct } from './panelPresentation';

function pushHeading(status: PhaseStatus, state: JobState | undefined): string {
  if (status === 'idle') return 'Upload not started';
  if (state === 'push_submitted') return 'Waiting for upload to start';
  if (status === 'error') return 'Push failed';
  return 'Pushing to S3';
}

function uploadNote(state: JobState | undefined): string {
  if (state === 'push_submitted') return 'Upload job submitted.';
  if (state === 'push_running') return 'Waiting for upload progress.';
  return 'Files have been uploaded to S3.';
}

export function UploadDetails({
  job,
  pushed,
  readOnly,
  actionPending,
  cancellationRequested,
  onCancel,
}: {
  job: DatasetJob | null | undefined;
  pushed: PhaseStatus;
  readOnly: boolean;
  actionPending: boolean;
  cancellationRequested: boolean;
  onCancel: () => void;
}) {
  const state = job?.state;
  const uploadProgress = job?.push_progress ?? null;
  const uploadTotalEstimated = uploadProgress?.estimated ?? uploadProgress?.objects?.estimated ?? false;
  const uploadActive = isActiveJobPhase(state, 'push');
  let uploadHeading = pushHeading(pushed, state);
  if (uploadActive && uploadProgress) uploadHeading = 'Uploading to S3';
  if (job?.error_message === 'Upload cancelled.') uploadHeading = 'Upload cancelled';

  return (
    <Box
      role="region"
      aria-label="Upload details"
      tabIndex={0}
      sx={{ ...PHASE_CARD_SX, ...(pushed === 'done' ? { height: 'auto' } : {}) }}
    >
      <Box
        sx={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'flex-start',
          flexWrap: 'wrap',
          gap: '16px',
          mb: '20px',
        }}
      >
        <Box sx={{ minWidth: 0 }}>
          {pushed === 'done' ? (
            <Alert severity="success" icon={<Icon sdsIcon="CheckCircle" sdsSize="s" color="green" />}>
              <Typography variant="body2" sx={{ fontWeight: 700 }}>
                Upload complete
              </Typography>
              <Typography variant="body2">{uploadNote(state)}</Typography>
            </Alert>
          ) : (
            <Typography variant="h6" color="text.secondary">
              {uploadHeading}
            </Typography>
          )}
          {uploadProgress?.objects && (
            <Typography variant="h4" sx={{ fontVariantNumeric: 'tabular-nums', mt: '4px' }}>
              <Box component="span" sx={{ fontWeight: 700 }}>
                {uploadProgress.objects.done.toLocaleString()}
              </Box>
              <Box component="span" sx={{ color: 'text.secondary' }}>
                {uploadProgress.objects.total !== null &&
                  ` / ${uploadProgress.objects.estimated ? '~' : ''}${uploadProgress.objects.total.toLocaleString()}`}
                {' objects uploaded'}
              </Box>
            </Typography>
          )}
        </Box>
        {!readOnly && uploadActive && job?.push_slurm_job_id && (
          <Box sx={{ '& button': { whiteSpace: 'nowrap' } }}>
            <Button
              sdsType="secondary"
              sdsStyle="outline"
              disabled={actionPending || cancellationRequested}
              onClick={onCancel}
            >
              {cancellationRequested ? 'Cancellation requested' : 'Cancel upload'}
            </Button>
            {cancellationRequested && (
              <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>
                Waiting for the cluster to confirm cancellation.
              </Typography>
            )}
          </Box>
        )}
      </Box>
      {pushed === 'active' && (
        <LinearProgress
          aria-label="Upload progress"
          variant={
            uploadProgress && uploadProgress.total > 0 && !uploadTotalEstimated ? 'determinate' : 'indeterminate'
          }
          value={uploadProgress ? toPct(uploadProgress.done, uploadProgress.total) : undefined}
          sx={{ height: 8, borderRadius: '6px', mb: '20px' }}
        />
      )}
      <Box sx={{ display: 'flex', flexWrap: 'wrap', columnGap: '24px', rowGap: '8px', color: 'text.secondary' }}>
        {uploadProgress && uploadProgress.total > 0 && (
          <Typography variant="body2">
            Size{' '}
            <Box component="span" sx={{ color: 'text.primary' }}>
              {formatBinaryBytes(uploadProgress.done)} / {uploadTotalEstimated ? '~' : ''}
              {formatBinaryBytes(uploadProgress.total)}
            </Box>
            {!uploadTotalEstimated && ` · ${toPct(uploadProgress.done, uploadProgress.total)}%`}
            {uploadProgress.eta && pushed === 'active' && !uploadTotalEstimated ? ` · ETA ${uploadProgress.eta}` : ''}
          </Typography>
        )}
        {uploadProgress?.elapsed && <Typography variant="body2">Elapsed: {uploadProgress.elapsed}</Typography>}
        {job?.push_slurm_job_id && <Typography variant="body2">SLURM job {job.push_slurm_job_id}</Typography>}
      </Box>
      {uploadTotalEstimated && pushed === 'active' && (
        <Typography variant="body2" color="text.secondary" sx={{ mt: '16px' }}>
          Calculating total…
        </Typography>
      )}
      {pushed === 'active' && !uploadProgress && (
        <Typography variant="body2" color="text.secondary" sx={{ mt: '16px' }}>
          {uploadNote(state)}
        </Typography>
      )}
    </Box>
  );
}
