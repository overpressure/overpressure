// SPDX-License-Identifier: Unlicense
// Save logs, from the headset's page or from where a run ended: the file chosen, the job's words.
import { pickPath } from "./bridge";

/** What a progress dialog says about a job. */
export interface JobWords {
  title: string;
  text: string;
  done: string;
}

/** Ask where the logs of CODENAME go; null when the owner cancels. */
export async function chooseLogsFile(codename: string): Promise<{ path: string; words: JobWords } | null> {
  const path = await pickPath({
    save: true,
    title: "Save the logs",
    suggested: `overpressure-logs-${codename}.zip`,
    filters: [{ name: "Zip", extensions: ["zip"] }],
  });
  if (!path) return null;
  return {
    path,
    words: {
      title: "Saving the logs",
      text: "The installer's logs and the headset's own go into one file, this computer's identifiers masked.",
      done: `The logs are in ${path}. Attach that file to your bug report.`,
    },
  };
}
