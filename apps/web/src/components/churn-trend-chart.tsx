"use client";

import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { MonthlyChurnPoint } from "@/lib/api";

interface ChurnTrendChartProps {
  data: MonthlyChurnPoint[];
}

export function ChurnTrendChart({ data }: ChurnTrendChartProps) {
  return (
    <div className="h-72 w-full" role="img" aria-label="Monthly churn trend chart from 2026-08 to 2026-11">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 12, right: 20, left: 4, bottom: 8 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
          <XAxis
            dataKey="period"
            tick={{ fontSize: 12, fill: "#475569" }}
            axisLine={{ stroke: "#cbd5e1" }}
          />
          <YAxis
            unit="%"
            domain={[0, 8]}
            tick={{ fontSize: 12, fill: "#475569" }}
            axisLine={{ stroke: "#cbd5e1" }}
          />
          <Tooltip
            formatter={(value: number | string) => [`${Number(value).toFixed(2)}%`]}
            contentStyle={{
              backgroundColor: "#ffffff",
              borderColor: "#e2e8f0",
              borderRadius: "0.5rem",
              fontSize: "0.875rem",
            }}
          />
          <Legend wrapperStyle={{ fontSize: "0.8125rem" }} />
          <Line
            type="monotone"
            dataKey="enterprise_churn_pct"
            name="Enterprise Churn (%)"
            stroke="#4f46e5"
            strokeWidth={3}
            dot={{ r: 5, fill: "#4f46e5" }}
            activeDot={{ r: 7 }}
          />
          <Line
            type="monotone"
            dataKey="overall_churn_pct"
            name="Overall Churn (%)"
            stroke="#64748b"
            strokeWidth={2}
            strokeDasharray="5 5"
            dot={{ r: 4, fill: "#64748b" }}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
