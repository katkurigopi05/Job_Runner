"use client";

import { ConversionSection } from "@/components/insights/conversion-section";
import { SalaryTrendsSection } from "@/components/insights/salary-trends-section";
import { SkillTrendsSection } from "@/components/insights/skill-trends-section";

export function InsightsWorkspace() {
  return (
    <div className="space-y-8">
      <ConversionSection />
      <SalaryTrendsSection />
      <SkillTrendsSection />
    </div>
  );
}
