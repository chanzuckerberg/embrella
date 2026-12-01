import type { DatasetSample, RequiredBioField } from '../../../types';
import { BIO_ROWS } from './bioClassificationRows';

export function isRequiredBioFieldMet(sample: DatasetSample, requiredBioField: RequiredBioField): boolean {
  if (!requiredBioField) return true;
  const row = BIO_ROWS.find((r) => r.key === requiredBioField);
  if (!row) return true;
  const name = (sample[row.nameKey] as string) ?? '';
  const id = (sample[row.idKey] as string) ?? '';
  return name.trim() !== '' && id.trim() !== '';
}
