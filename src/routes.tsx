import { createBrowserRouter, Navigate } from "react-router";
import { AdminShell } from "./shell";
import {
  AdminOverview,
  IntegrationsSecurity,
  MonitoringAudit,
  PoliciesAI,
  UserManagement,
  VendorManagement,
  TaxKnowledgeBase,
  DeadlinesCalendar,
} from "./pages";
import { AuditorShell } from "./auditor-shell";
import { AuditTrail, AuditorDashboard, DecisionReview, FinBot, ReportsForecast, TaxAnnexures } from "./auditor-pages";
import RegistrationPage from "./pages/RegistrationPage";
import LoginPage from "./pages/LoginPage";
import { ForgotPasswordPage, ResetPasswordPage } from "./pages/PasswordResetPages";
import PendingRegistrations from "./pages/admin/PendingRegistrations";
import EmailLogPage from "./pages/admin/EmailLogPage";
import FinanceOfficerDashboard from "./pages/finance/FinanceOfficerDashboard";
import Home from "./pages/Home";
import RequireRole from "./utils/RequireRole";
import VendorTemplatesPage from "./pages/admin/VendorTemplatesPage";

// Each role's screens open only for a signed-in user with that role (see utils/RequireRole).
const financeDashboard = (
  <RequireRole roles={["finance_officer"]}>
    <FinanceOfficerDashboard />
  </RequireRole>
);

export const router = createBrowserRouter([
  { path: "/", Component: Home },
  {
    path: "/admin",
    element: (
      <RequireRole roles={["administrator"]}>
        <AdminShell />
      </RequireRole>
    ),
    children: [
      { index: true, element: <Navigate replace to="/admin/overview" /> },
      { path: "overview", Component: AdminOverview },
      { path: "users", Component: UserManagement },
      { path: "vendors", Component: VendorManagement },
      { path: "vendor-templates", Component: VendorTemplatesPage },
      { path: "policies-ai", Component: PoliciesAI },
      { path: "tax-kb", Component: TaxKnowledgeBase },
      { path: "monitoring-audit", Component: MonitoringAudit },
      { path: "deadlines", Component: DeadlinesCalendar },
      { path: "integrations-security", Component: IntegrationsSecurity },
      // Pending registrations now live inside User Management; old links go there.
      { path: "requests", Component: PendingRegistrations },
      { path: "emails", Component: EmailLogPage },
      { path: "registrations", element: <Navigate replace to="/admin/requests" /> },
      { path: "dashboard", element: <Navigate replace to="/admin/overview" /> },
    ],
  },
  {
    path: "/auditor",
    element: (
      <RequireRole roles={["auditor"]}>
        <AuditorShell />
      </RequireRole>
    ),
    children: [
      { index: true, element: <Navigate replace to="/auditor/dashboard" /> },
      { path: "dashboard", Component: AuditorDashboard },
      { path: "audit-trail", Component: AuditTrail },
      { path: "decision-review", Component: DecisionReview },
      { path: "reports-forecast", Component: ReportsForecast },
      { path: "tax-annexures", Component: TaxAnnexures },
      { path: "finbot", Component: FinBot },
    ],
  },
  { path: "/register", Component: RegistrationPage },
  { path: "/login", Component: LoginPage },
  { path: "/forgot-password", Component: ForgotPasswordPage },
  { path: "/reset-password", Component: ResetPasswordPage },
  { path: "/officer/dashboard", element: financeDashboard },
  { path: "/finance", element: financeDashboard },
  { path: "/finance-officer", element: financeDashboard },
  { path: "*", element: <Navigate replace to="/" /> },
]);
