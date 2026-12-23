import type { Metadata } from "next";
import Deployment from "@/components/site/Deployment";

export const metadata: Metadata = {
  title: "Deployment — Chakravyuh",
  description: "How Chakravyuh runs serverless on AWS: architecture, request flows, Terraform and cost.",
};

export default function DeploymentPage() {
  return <Deployment />;
}
