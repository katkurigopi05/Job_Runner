"use client";

import { useMemo, useState } from "react";
import {
  getCoreRowModel,
  getSortedRowModel,
  getFilteredRowModel,
  useReactTable,
  type SortingState,
} from "@tanstack/react-table";
import type { ApplicationListItem } from "@/lib/api";
import { applicationRows, applicationColumns } from "@/lib/application-table";
import { ApplicationDataTable } from "@/components/application-data-table";

export function ApplicationsTable({
  applications,
}: {
  applications: ApplicationListItem[];
}) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const [globalFilter, setGlobalFilter] = useState("");
  const data = useMemo(
    () => applicationRows(applications),
    [applications],
  );
  const table = useReactTable({
    data,
    columns: applicationColumns,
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
      label="Applications"
      search={globalFilter}
      onSearch={setGlobalFilter}
    />
  );
}
