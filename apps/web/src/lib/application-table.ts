import type { ColumnDef } from "@tanstack/react-table";
import type { ApplicationListItem } from "./api";

export interface ApplicationRow {
  id: string;
  application: ApplicationListItem;
  company: string;
  role: string;
  status: string;
  score: number | undefined;
  created: number;
  updated: number;
}

export function applicationRows(
  applications: ApplicationListItem[],
  outcomes = false,
): ApplicationRow[] {
  return applications.map((application) => {
    let company = "Unknown company";
    try {
      company = new URL(application.url).hostname;
    } catch {
      /* legacy URL */
    }
    return {
      id: application.id,
      application,
      company,
      role: application.match?.title ?? application.url,
      status: outcomes
        ? (application.outcome ??
          (application.status === "submitted"
            ? "awaiting"
            : application.status))
        : application.status,
      score: application.match?.score,
      created: Date.parse(application.created_at),
      updated: Date.parse(application.updated_at),
    };
  });
}

export const applicationColumns: ColumnDef<ApplicationRow>[] = [
  {
    accessorKey: "company",
    header: "Company / Role",
    sortingFn: "alphanumeric",
    accessorFn: (row) => `${row.company} ${row.role}`,
    sortDescFirst: false,
  },
  { accessorKey: "status", header: "Status", sortDescFirst: false },
  { accessorKey: "created", header: "Created", enableGlobalFilter: false },
];
export const trackerColumns: ColumnDef<ApplicationRow>[] = [
  applicationColumns[0],
  applicationColumns[1],
  {
    accessorKey: "score",
    header: "Match Score",
    sortUndefined: "last",
    enableGlobalFilter: false,
  },
  { accessorKey: "updated", header: "Updated", enableGlobalFilter: false },
];
