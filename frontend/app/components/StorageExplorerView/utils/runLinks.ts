import { RunLinkDirection, StorageRunLink } from '../types';

const VERBS: Record<RunLinkDirection, string> = {
  uses: 'uses',
  produces: 'produces',
  used_by: 'used by',
  produced_by: 'produced by',
};

/**
 * A link as a phrase, e.g. "produced by cdpp/run007".
 */
export function formatRunLink(link: StorageRunLink): string {
  return `${VERBS[link.direction]} ${link.software}/${link.runName}`;
}
