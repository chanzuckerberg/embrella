import { StorageRunRow } from '../types';

/**
 * Directories a session or software-folder decision should be written to.
 *
 * A folder with no hidden runs gets one decision on the folder itself. A folder
 * whose runs are partly hidden by filters gets one decision per shown run, so
 * nobody else's runs inherit it:
 *
 *   owner=alice, aretomo3/26mar02a holds alice/run001 and bob/run002
 *     unfiltered -> [aretomo3/26mar02a]           covers both runs
 *     filtered   -> [aretomo3/26mar02a/run001]    alice's run only
 *
 * The session-root leaf is skipped when filtered: its directory is the folder.
 */
export function decisionPrefixes(runs: StorageRunRow[], hiddenRunsBySoftware: Record<string, number>): string[] {
  const prefixes = new Set<string>();

  for (const run of runs) {
    if (!hiddenRunsBySoftware[run.software]) {
      prefixes.add(run.softwarePathPrefix);
      continue;
    }

    if (run.pathPrefix === run.softwarePathPrefix) continue;

    prefixes.add(run.pathPrefix);
  }

  return [...prefixes];
}

/** Runs filters hide under the folders `runs` span, e.g. 1 when bob's run002 is filtered out. */
export function hiddenRunCount(runs: StorageRunRow[], hiddenRunsBySoftware: Record<string, number>): number {
  const folders = new Set(runs.map((run) => run.software));
  return [...folders].reduce((sum, software) => sum + (hiddenRunsBySoftware[software] ?? 0), 0);
}
