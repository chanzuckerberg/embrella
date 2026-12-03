import { Icon } from '@czi-sds/components';
import { Alert, Box, Typography } from '@mui/material';

import type { PhaseStatus } from '../../../submitPhases';
import type { JobValidation, SyncSummary, ValidationWarning } from '../../../types';
import { PHASE_CARD_SX, pluralWarnings, summaryLine } from './panelPresentation';

function validationSeverity(validation: JobValidation): 'success' | 'warning' | 'error' | 'info' {
  if (validation.status === 'unavailable') return 'info';
  if (validation.status !== 'passed') return 'error';
  return validation.warnings.length ? 'warning' : 'success';
}

function validationTitle(validation: JobValidation): string {
  if (validation.status === 'unavailable') return 'Validation unavailable';
  if (validation.status !== 'passed') return 'Validation found blocking issues';
  return validation.warnings.length
    ? `Validation passed with ${pluralWarnings(validation.warnings.length)}`
    : 'Validation passed';
}

function validationBody(validation: JobValidation): string {
  if (validation.status === 'unavailable')
    return 'The validation result could not be obtained. Retry preparation and validation before uploading.';
  if (validation.status !== 'passed') return 'These issues must be resolved before the deposition can be pushed.';
  return validation.warnings.length ? 'You can submit - review the warnings below before you do.' : 'You can submit.';
}

function WarningsList({ warnings, blocking }: { warnings: ValidationWarning[]; blocking?: boolean }) {
  return (
    <Box sx={{ border: '1px solid', borderColor: 'divider', borderRadius: '6px', mt: '20px' }}>
      {warnings.map((w, i) => (
        <Box
          key={`${w.message}-${i}`}
          sx={{ display: 'flex', gap: '12px', p: '16px', borderTop: i ? '1px solid' : 'none', borderColor: 'divider' }}
        >
          <Icon sdsIcon="ExclamationMarkCircle" sdsSize="s" color={blocking ? 'red' : 'yellow'} />
          <Box>
            <Typography variant="body2">{w.message}</Typography>
            {w.path && (
              <Typography variant="caption" sx={{ fontFamily: 'monospace', color: 'text.secondary' }}>
                {w.path}
              </Typography>
            )}
          </Box>
        </Box>
      ))}
    </Box>
  );
}

export function ValidationDetails({
  sync,
  validation,
  summary,
  result,
}: {
  sync: PhaseStatus;
  validation: PhaseStatus;
  summary?: SyncSummary | null;
  result?: JobValidation | null;
}) {
  const warnings = result?.warnings ?? [];
  const blockingIssues = result?.blocking_issues ?? [];

  return (
    <Box role="region" aria-label="Validation details" tabIndex={0} sx={PHASE_CARD_SX}>
      {sync === 'done' && (
        <Box sx={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 1 }}>
          <Icon sdsIcon="CheckCircle" sdsSize="s" color="green" />
          <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
            Local sync complete
          </Typography>
          {summary && (
            <Typography variant="caption" color="text.secondary">
              · {summaryLine(summary)}
            </Typography>
          )}
        </Box>
      )}

      <Typography variant="h6" sx={{ fontWeight: 700, mt: '24px', mb: '20px' }}>
        Pre-flight validation
      </Typography>
      {result ? (
        <>
          <Alert severity={validationSeverity(result)}>
            <Typography variant="body2" sx={{ fontWeight: 700 }}>
              {validationTitle(result)}
            </Typography>
            <Typography variant="body2">{validationBody(result)}</Typography>
          </Alert>
          {warnings.length > 0 && <WarningsList warnings={warnings} />}
          {blockingIssues.length > 0 && <WarningsList warnings={blockingIssues} blocking />}
        </>
      ) : (
        <Alert severity="info">
          {validation === 'active'
            ? 'Pre-flight validation is running.'
            : 'Pre-flight validation has not run. Upload requires a passed check.'}
        </Alert>
      )}
    </Box>
  );
}
