"use client";

import { useMemo, useState } from "react";
import {
  getCoreRowModel,
  getSortedRowModel,
  getFilteredRowModel,
  useReactTable,
  type SortingState,
} from "@tanstack/react-table";
import type { Application, Match } from "@/lib/api";
import { applicationRows, trackerColumns } from "@/lib/application-table";
import { ApplicationDataTable } from "@/components/application-data-table";
import { RecruiterPanel } from "./recruiter-panel";

const NO_MATCHES: Match[] = [];

export function TrackerTable({
  applications,
  matches = NO_MATCHES,
}: {
  applications: Application[];
  matches?: Match[];
}) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const [globalFilter, setGlobalFilter] = useState("");
  const [openRecruiterId, setOpenRecruiterId] = useState<string | null>(null);
  const data = useMemo(
    () => applicationRows(applications, matches, true),
    [applications, matches],
  );
  const table = useReactTable({
    data,
    columns: trackerColumns,
    state: { sorting, globalFilter },
    onSortingChange: setSorting,
    onGlobalFilterChange: setGlobalFilter,
    getRowId: (row) => row.id,
    globalFilterFn: "includesString",
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
  });
  return (
    <ApplicationDataTable
      table={table}
      label="Tracker"
      search={globalFilter}
      onSearch={setGlobalFilter}
      renderRowAction={(row) => {
        const isOpen = openRecruiterId === row.id;
        return (
          <button
            type="button"
            aria-expanded={isOpen}
            aria-controls={`recruiter-panel-${row.id}`}
            onClick={() =>
              setOpenRecruiterId((current) =>
                current === row.id ? null : row.id,
              )
            }
            className="rounded border border-rule bg-paper px-2.5 py-1 text-xs font-medium text-ink hover:bg-paper-high focus-visible:outline-2"
          >
            Recruiter
          </button>
        );
      }}
      renderExpandedRow={(row) =>
        openRecruiterId === row.id ? (
          <RecruiterPanel
            key={row.id}
            applicationId={row.id}
            role={row.role}
            company={row.company}
            onClose={() => setOpenRecruiterId(null)}
          />
        ) : null
      }
    />
  );
}
