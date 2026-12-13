import { Component, Suspense, lazy as reactLazy } from "react"
import { Routes, Route, Navigate, useLocation, useParams } from "react-router-dom"

import ProtectedRoute from "./components/ProtectedRoute"
import Layout from "./components/Layout"
import { PageLoading } from "./components/ui/PageLayout"
// Temporarily disabled for debugging login issue

// Auth - Keep non-lazy for fast initial load
import Login from "./pages/Login"

// Public user pages - Keep non-lazy
import TrafficFlowParser from "./pages/user/TrafficFlowParser"
import SurveyError from "./pages/user/SurveyError"
import AdPixelThankYou from "./pages/user/AdPixelThankYou"
import SurveyResponse from "./pages/user/SurveyResponse"
import MysteryShopperForm from "./pages/user/MysteryShopperForm"

// ============== PANEL MODULE (Lazy Loaded) ==============
import PanelProtectedRoute from "./panel/components/PanelProtectedRoute"

const PanelLogin = lazy(() => import("./panel/pages/PanelLogin"))
const PanelSignup = lazy(() => import("./panel/pages/PanelSignup"))
const PanelForgotPassword = lazy(() => import("./panel/pages/PanelForgotPassword"))
const PanelResetPassword = lazy(() => import("./panel/pages/PanelResetPassword"))
const PanelLayout = lazy(() => import("./panel/components/layout/PanelLayout"))
const PanelDashboard = lazy(() => import("./panel/pages/PanelDashboard"))
const PanelProfile = lazy(() => import("./panel/pages/PanelProfile"))
const PanelRewards = lazy(() => import("./panel/pages/PanelRewards"))
const WhyJoin = lazy(() => import("./panel/pages/WhyJoin"))
const RewardsInfo = lazy(() => import("./panel/pages/RewardsInfo"))
const Terms = lazy(() => import("./panel/pages/Terms"))
const Privacy = lazy(() => import("./panel/pages/Privacy"))
const FAQ = lazy(() => import("./panel/pages/FAQ"))
const Unsubscribe = lazy(() => import("./panel/pages/Unsubscribe"))

// ============== LAZY LOADED PAGES ==============
// Main Pages
const Dashboard = lazy(() => import("./pages/Dashboard"))
const Marketing = lazy(() => import("./pages/Marketing"))
const LinkedInAutomationPage = lazy(() => import("./pages/marketing/LinkedInAutomationPage"))
const Finance = lazy(() => import("./pages/Finance"))
const Operations = lazy(() => import("./pages/Operations"))
const OpsDashboard = lazy(() => import("./pages/operations/OpsDashboard"))
const HR = lazy(() => import("./pages/HR"))
// Panel module: five sections (Overview, Members, Recruitment, Profiling & Quality, Rewards)
const PanelAdminOverview = lazy(() => import("./pages/panel-admin/PanelOverview"))
const PanelAdminMembers = lazy(() => import("./pages/panel-admin/PanelSections").then((m) => ({ default: m.MembersSection })))
const PanelAdminRecruitment = lazy(() => import("./pages/panel-admin/PanelSections").then((m) => ({ default: m.RecruitmentSection })))
const PanelAdminQuality = lazy(() => import("./pages/panel-admin/PanelSections").then((m) => ({ default: m.QualitySection })))
const PanelAdminRewards = lazy(() => import("./pages/panel-admin/PanelSections").then((m) => ({ default: m.RewardsSection })))
const PanelSettings = lazy(() => import("./pages/panel-admin/PanelSettings"))
const PanelMemberDetail = lazy(() => import("./pages/panel-admin/PanelMemberDetail"))

// Sales Pages
const Campaign = lazy(() => import("./pages/campaign/CampaignPage"))
const Leads = lazy(() => import("./pages/sales/Leads"))
const Contacts = lazy(() => import("./pages/sales/Contacts"))
const ContactsImport = lazy(() => import("./pages/sales/ContactsImport"))
const CompanyDetail = lazy(() => import("./pages/sales/CompanyDetail"))
const RFQ = lazy(() => import("./pages/sales/RFQ"))
const RFQReviewQueue = lazy(() => import("./pages/sales/RFQReviewQueue"))
const RFQEstimate = lazy(() => import("./pages/sales/RFQEstimate"))
const Accounts = lazy(() => import("./pages/sales/Accounts"))
const ColdOutreach = lazy(() => import("./pages/sales/Outreach"))
const AILeadDetail = lazy(() => import("./pages/sales/campaign/AILeadDetail"))
const SalesDashboard = lazy(() => import("./pages/sales/SalesDashboard"))

// AI Agent Pages

// Operations Pages
const ClientsPage = lazy(() => import("./pages/operations/ClientsPage"))
const VendorsPage = lazy(() => import("./pages/operations/VendorsPage"))
const AdTrafficPage = lazy(() => import("./pages/operations/AdTrafficPage"))
const SurveyDashboardsPage = lazy(() => import("./pages/operations/SurveyDashboardsPage"))
const ClientQuotaPage = lazy(() => import("./pages/user/ClientQuotaPage"))
const QREPage = lazy(() => import("./pages/operations/QREPage"))
const ProjectsPage = lazy(() => import("./pages/operations/ProjectsPage"))
const ProjectDetail = lazy(() => import("./pages/operations/ProjectDetail"))
const ProjectQualifications = lazy(() => import("./pages/operations/ProjectQualifications"))
const SurveyPool = lazy(() => import("./pages/operations/surveyPool/SurveyPool"))
const PotentialClients = lazy(() => import("./pages/operations/PotentialClients"))
const RateCard = lazy(() => import("./pages/operations/RateCard"))
const YieldManagement = lazy(() => import("./pages/operations/YieldManagement"))
// Traffic entries (the CPX callback log page was removed from the UI)
const TrafficPage = lazy(() => import("./pages/operations/TrafficPage"))
const AccountsPage = lazy(() => import("./pages/operations/AccountsPage"))
const OpsProjectsList = lazy(() => import("./pages/operations/opsProjects/OpsProjectsList"))
const OpsProjectSurveys = lazy(() => import("./pages/operations/opsProjects/OpsProjectSurveys"))
const OpsSurveySources = lazy(() => import("./pages/operations/opsProjects/OpsSurveySources"))
const OpsProjectReport = lazy(() => import("./pages/operations/opsProjects/OpsProjectReport"))

// Old Research Desk addresses (the retired legacy segment) moved under /operations/projects/research/...
function RedirectOpsProjectSurveys() {
  const { projectId } = useParams()
  return <Navigate to={`/admin/operations/projects/research/${projectId}`} replace />
}
function RedirectOpsProjectReport() {
  const { projectId } = useParams()
  return <Navigate to={`/admin/operations/projects/research/${projectId}/report`} replace />
}
function RedirectOpsSurveySources() {
  const { projectId, surveyId } = useParams()
  return <Navigate to={`/admin/operations/projects/research/${projectId}/surveys/${surveyId}`} replace />
}
// a lead's page before the AI Database and Campaign records became one list (2026-12-13)
function LegacyLeadRedirect() {
  const { leadId } = useParams()
  return <Navigate to={`/admin/campaign/records/${leadId}`} replace />
}
// /admin/sales/campaign/<rest> -> /admin/campaign/<rest>,
// /admin/sales/outreach -> /admin/campaign/outreach (query and state kept)
function LegacyCampaignRedirect() {
  const { pathname, search, state } = useLocation()
  const to = pathname
    .replace(/^\/admin\/sales\/campaign/, "/admin/campaign")
    .replace(/^\/admin\/sales\/outreach/, "/admin/campaign/outreach")
  return <Navigate to={to + search} state={state} replace />
}

// Finance Pages
const FinanceCustomersImport = lazy(() => import("./pages/finance/CustomersImport"))
const EstimatesImport = lazy(() => import("./pages/finance/EstimatesImport"))
const InvoicesImport = lazy(() => import("./pages/finance/InvoicesImport"))
const InvoiceDetailPage = lazy(() => import("./pages/finance/InvoiceDetailPage"))
const BillsPage = lazy(() => import("./pages/finance/BillsPage"))
const BillsImport = lazy(() => import("./pages/finance/BillsImport"))
const BillDetailPage = lazy(() => import("./pages/finance/BillDetailPage"))
const PaymentsPage = lazy(() => import("./pages/finance/PaymentsPage"))
const PaymentsImport = lazy(() => import("./pages/finance/PaymentsImport"))
const PurchaseOrdersImport = lazy(() => import("./pages/finance/PurchaseOrdersImport"))
const ReportsPage = lazy(() => import("./pages/finance/ReportsPage"))
// Every Finance tab is the shared list; a row opens FinanceRecordPage in a new tab (owner 2026-10-26)
const FinanceListPage = lazy(() => import("./pages/finance/FinanceListPage"))
const FinanceRecordPage = lazy(() => import("./pages/finance/FinanceRecordPage"))

// Vendor Pages
const VendorDashboard = lazy(() => import("./pages/vendor/VendorDashboard"))
const VendorLeadsPage = lazy(() => import("./pages/vendor/VendorLeadsPage"))
const VendorVendorsPage = lazy(() => import("./pages/vendor/VendorsPage"))

// Profile Page
const MyProfile = lazy(() => import("./pages/MyProfile"))

// Mail Pool - Original inbox view
const MailPool = lazy(() => import("./pages/MailPool"))

// Gmail Setup Page
const GmailSetup = lazy(() => import("./pages/GmailSetup"))

// Settings Page
const Settings = lazy(() => import("./pages/Settings"))

// Logs Page
const LogsPage = lazy(() => import("./pages/LogsPage"))

// Projects Page

// Support Page
const Support = lazy(() => import("./pages/Support"))

// AI Approvals Page (AI decision engine queue)
const AIApprovals = lazy(() => import("./pages/ai/AIApprovals"))
const ReviewQueue = lazy(() => import("./pages/ReviewQueue"))
const CommandCentre = lazy(() => import("./pages/CommandCentre"))

// CRM Spine Pages (canonical accounts/contacts/opportunities)
const CrmDashboard = lazy(() => import("./pages/crm/CrmDashboard"))
const Pipeline = lazy(() => import("./pages/crm/Pipeline"))
const AccountTimeline = lazy(() => import("./pages/crm/AccountTimeline"))
const Account360 = lazy(() => import("./pages/crm/Account360"))
const CrmTasks = lazy(() => import("./pages/crm/CrmTasks"))
const CrmReports = lazy(() => import("./pages/crm/CrmReports"))

// Surveys
const SurveyRevenue = lazy(() => import("./pages/surveys/SurveyRevenue"))
import FeedbackHost from "./components/FeedbackHost"
const NotFound = lazy(() => import("./pages/NotFound"))
const MarketingWebsites = lazy(() => import("./pages/marketing/MarketingWebsites"))
const MarketingMedia = lazy(() => import("./pages/marketing/MarketingMedia"))
const MarketingIntegrations = lazy(() => import("./pages/marketing/MarketingIntegrations"))
const MarketingContent = lazy(() => import("./pages/marketing/MarketingContent"))
const MarketingInbox = lazy(() => import("./pages/marketing/MarketingInbox"))
const MarketingReport = lazy(() => import("./pages/marketing/MarketingReport"))
const MarketingDecisions = lazy(() => import("./pages/marketing/MarketingDecisions"))
const MarketingDashboard = lazy(() => import("./pages/marketing/MarketingDashboard"))
const MarketingNewsletter = lazy(() => import("./pages/marketing/MarketingNewsletter"))
const AIAssistant = lazy(() => import("./pages/assistant/AIAssistant"))

// Wrapper for lazy loaded pages with consistent loading state. The error
// boundary keeps the shell (sidebar, top bar) when a page fails, and resets
// when you navigate away.
const LazyPage = ({ children }) => {
  const location = useLocation()
  return (
    <PageErrorBoundary key={location.pathname}>
      <Suspense fallback={<PageLoading />}>
        {children}
      </Suspense>
    </PageErrorBoundary>
  )
}

class PageErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidCatch(error, info) {
    console.error("Page crashed:", error, info?.componentStack)
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div role="alert" style={{ padding: 32, maxWidth: 560 }}>
        <h2 style={{ marginBottom: 8 }}>This page could not be shown</h2>
        <p style={{ color: "#5c5c5c", marginBottom: 16 }}>
          {String(this.state.error?.message || this.state.error)}
        </p>
        <button className="btn btn-primary" onClick={() => window.location.reload()}>Reload</button>
      </div>
    )
  }
}

// A tab opened before a deploy still runs the old bundle and asks for page
// chunks the new build no longer has; the import fails and the page used to
// go blank. Reload once to pick up the new build; if it still fails, the
// error reaches PageErrorBoundary.
function lazy(factory) {
  return reactLazy(() =>
    factory().then(
      (module) => {
        try { sessionStorage.removeItem("chunk-reload") } catch (_) {}
        return module
      },
      (error) => {
        let reloaded = false
        try { reloaded = sessionStorage.getItem("chunk-reload") === "1" } catch (_) {}
        if (!reloaded) {
          try { sessionStorage.setItem("chunk-reload", "1") } catch (_) {}
          window.location.reload()
          return new Promise(() => {})
        }
        throw error
      },
    ),
  )
}

function App() {
  return (
    <>
    <FeedbackHost />
    <Routes>
      {/* Default: when you run app locally, go to admin login */}
      <Route path="/" element={<Navigate to="/admin/login" replace />} />

      {/* Public user pages */}
      <Route path="/takesurvey" element={<TrafficFlowParser />} />
      <Route path="/survey-start" element={<TrafficFlowParser />} />
      <Route path="/mystery-shopper/:auditId" element={<MysteryShopperForm />} />
      <Route path="/quotas/:slug" element={<LazyPage><ClientQuotaPage /></LazyPage>} />
      <Route path="/survey-error" element={<SurveyError />} />
      <Route path="/nosurvey" element={<SurveyError />} />
      <Route path="/adpixel" element={<AdPixelThankYou />} />
      <Route path="/response" element={<SurveyResponse />} />
      <Route path="/survey-response" element={<SurveyResponse />} />

      {/* ============== SURVEY PANEL ROUTES ============== */}
      {/* Panel Public Pages (no auth required) */}
      <Route path="/panel/login" element={<LazyPage><PanelLogin /></LazyPage>} />
      <Route path="/panel/signup" element={<LazyPage><PanelSignup /></LazyPage>} />
      <Route path="/panel/forgot-password" element={<LazyPage><PanelForgotPassword /></LazyPage>} />
      {/* Landing page for the ?token=... link in the password-reset email */}
      <Route path="/panel/reset-password" element={<LazyPage><PanelResetPassword /></LazyPage>} />
      <Route path="/panel/why-join" element={<LazyPage><WhyJoin /></LazyPage>} />
      <Route path="/panel/rewards-info" element={<LazyPage><RewardsInfo /></LazyPage>} />
      <Route path="/panel/terms" element={<LazyPage><Terms /></LazyPage>} />
      <Route path="/panel/privacy" element={<LazyPage><Privacy /></LazyPage>} />
      <Route path="/panel/unsubscribe" element={<LazyPage><Unsubscribe /></LazyPage>} />
      <Route path="/panel/faq" element={<LazyPage><FAQ /></LazyPage>} />

      {/* Panel Protected Routes (auth required) */}
      <Route
        path="/panel"
        element={
          <PanelProtectedRoute>
            <LazyPage><PanelLayout /></LazyPage>
          </PanelProtectedRoute>
        }
      >
        <Route index element={<Navigate to="/panel/dashboard" replace />} />
        <Route path="dashboard" element={<LazyPage><PanelDashboard /></LazyPage>} />
        <Route path="profile" element={<LazyPage><PanelProfile /></LazyPage>} />
        <Route path="rewards" element={<LazyPage><PanelRewards /></LazyPage>} />
      </Route>

      {/* Admin login page */}
      <Route path="/admin/login" element={<Login />} />

      {/* Admin protected routes */}
      <Route
        path="/admin"
        element={
          <ProtectedRoute>
            <Layout />
          </ProtectedRoute>
        }
      >
        <Route index element={<Navigate to="/admin/dashboard" replace />} />
        {/* Dashboard */}
        <Route path="dashboard" element={<LazyPage><Dashboard /></LazyPage>} />

        {/* Sales Routes */}
        <Route path="sales" element={<LazyPage><SalesDashboard /></LazyPage>} />
        <Route path="sales/leads" element={<LazyPage><Leads /></LazyPage>} />
        <Route path="sales/leads/import" element={<Navigate to="/admin/campaign" replace />} />
        <Route path="sales/contacts" element={<LazyPage><Contacts /></LazyPage>} />
        <Route path="sales/contacts/import" element={<LazyPage><ContactsImport /></LazyPage>} />
        <Route path="sales/companies/:companyName" element={<LazyPage><CompanyDetail /></LazyPage>} />
        <Route path="sales/rfq" element={<LazyPage><RFQ /></LazyPage>} />
        <Route path="sales/rfq/review-queue" element={<LazyPage><RFQReviewQueue /></LazyPage>} />
        <Route path="sales/rfq/:rfqId/estimate" element={<LazyPage><RFQEstimate /></LazyPage>} />
        {/* RightSidebar has linked to /admin/sales/account since it was written;
            this route was never registered, so the nav item was a dead link. */}
        <Route path="sales/account" element={<LazyPage><Accounts /></LazyPage>} />
        <Route path="sales/accounts" element={<LazyPage><Accounts /></LazyPage>} />

        {/* Campaign -- its own module since 2026-12-01 (was Sales > Campaign).
            The old /admin/sales/campaign/* and /admin/sales/outreach URLs
            (bookmarks, Command Centre links) redirect here. */}
        <Route path="campaign" element={<LazyPage><Campaign /></LazyPage>} />
        <Route path="campaign/list" element={<Navigate to="/admin/campaign?tab=records" replace />} />
        <Route path="campaign/ai-leads" element={<Navigate to="/admin/campaign?tab=records" replace />} />
        <Route path="campaign/records/:leadId" element={<LazyPage><AILeadDetail /></LazyPage>} />
        <Route path="campaign/ai-leads/:leadId" element={<LegacyLeadRedirect />} />
        <Route path="campaign/email-patterns" element={<Navigate to="/admin/campaign" replace />} />
        <Route path="campaign/workflow" element={<Navigate to="/admin/campaign" replace />} />
        <Route path="campaign/outreach" element={<LazyPage><ColdOutreach /></LazyPage>} />
        <Route path="sales/campaign/*" element={<LegacyCampaignRedirect />} />
        <Route path="sales/outreach" element={<LegacyCampaignRedirect />} />

        {/* AI Agent was retired 2026-10-24 (no job ever ran); lead-gen runs
            from the scheduled pipeline. Old bookmarks land on Leads. */}
        <Route path="sales/company-upload" element={<Navigate to="/admin/sales/leads" replace />} />
        <Route path="sales/agent-dashboard" element={<Navigate to="/admin/sales/leads" replace />} />
        <Route path="sales/agent-settings" element={<Navigate to="/admin/sales/leads" replace />} />

        {/* Marketing */}
        <Route path="marketing" element={<LazyPage><Marketing /></LazyPage>} />
        <Route path="marketing/linkedin" element={<LazyPage><LinkedInAutomationPage /></LazyPage>} />
        <Route path="marketing/websites" element={<LazyPage><MarketingWebsites /></LazyPage>} />
        <Route path="marketing/media" element={<LazyPage><MarketingMedia /></LazyPage>} />
        <Route path="marketing/integrations" element={<LazyPage><MarketingIntegrations /></LazyPage>} />
        <Route path="marketing/content" element={<LazyPage><MarketingContent /></LazyPage>} />
        <Route path="marketing/inbox" element={<LazyPage><MarketingInbox /></LazyPage>} />
        <Route path="marketing/report" element={<LazyPage><MarketingReport /></LazyPage>} />
        <Route path="marketing/decisions" element={<LazyPage><MarketingDecisions /></LazyPage>} />
        <Route path="marketing/dashboard" element={<LazyPage><MarketingDashboard /></LazyPage>} />
        <Route path="marketing/newsletter" element={<LazyPage><MarketingNewsletter /></LazyPage>} />
        <Route path="ai-assistant" element={<LazyPage><AIAssistant /></LazyPage>} />
        <Route path="knowledge-base" element={<Navigate to="/admin/ai-assistant" replace />} />

        {/* Finance Routes - Flat structure like Operations */}
        <Route path="finance" element={<LazyPage><Finance /></LazyPage>} />
        <Route path="finance/customers" element={<LazyPage><FinanceListPage key="customers" kind="customers" importPath="/admin/finance/customers/import" /></LazyPage>} />
        <Route path="finance/customers/import" element={<LazyPage><FinanceCustomersImport /></LazyPage>} />
        <Route path="finance/vendors" element={<LazyPage><FinanceListPage key="vendors" kind="vendors" /></LazyPage>} />
        <Route path="finance/invoices" element={<LazyPage><FinanceListPage key="invoices" kind="invoices" importPath="/admin/finance/invoices/import" /></LazyPage>} />
        <Route path="finance/invoices/import" element={<LazyPage><InvoicesImport /></LazyPage>} />
        <Route path="finance/invoices/:id" element={<LazyPage><InvoiceDetailPage /></LazyPage>} />
        <Route path="finance/bills" element={<LazyPage><FinanceListPage key="bills" kind="bills" importPath="/admin/finance/bills/import" /></LazyPage>} />
        <Route path="finance/bills/import" element={<LazyPage><BillsImport /></LazyPage>} />
        <Route path="finance/bills/:id" element={<LazyPage><BillDetailPage /></LazyPage>} />
        <Route path="finance/expenses" element={<LazyPage><FinanceListPage key="expenses" kind="expenses" /></LazyPage>} />
        <Route path="finance/purchase-orders" element={<LazyPage><FinanceListPage key="purchase_orders" kind="purchase_orders" importPath="/admin/finance/purchase-orders/import" /></LazyPage>} />
        <Route path="finance/purchase-orders/import" element={<LazyPage><PurchaseOrdersImport /></LazyPage>} />
        <Route path="finance/payments" element={<LazyPage><FinanceListPage key="payments" kind="payments" importPath="/admin/finance/payments/import" /></LazyPage>} />
        <Route path="finance/payments/import" element={<LazyPage><PaymentsImport /></LazyPage>} />
        <Route path="finance/reports" element={<LazyPage><ReportsPage /></LazyPage>} />
        <Route path="finance/reports/:reportId" element={<LazyPage><ReportsPage /></LazyPage>} />
        <Route path="finance/items" element={<LazyPage><FinanceListPage key="items" kind="items" /></LazyPage>} />
        <Route path="finance/estimates" element={<LazyPage><FinanceListPage key="estimates" kind="estimates" importPath="/admin/finance/estimates/import" /></LazyPage>} />
        <Route path="finance/record/:kind/:id" element={<LazyPage><FinanceRecordPage /></LazyPage>} />
        <Route path="finance/estimates/import" element={<LazyPage><EstimatesImport /></LazyPage>} />
        <Route
          path="finance/settings"
          element={<div style={{ padding: "2rem" }}>Finance Settings (Coming Soon)</div>}
        />

        {/* Settings */}
        <Route path="settings" element={<LazyPage><Settings /></LazyPage>} />

        {/* Profile */}
        <Route path="profile" element={<LazyPage><MyProfile /></LazyPage>} />

        {/* Mail Pool - Consolidated Email Activity */}
        <Route path="mail-pool" element={<LazyPage><MailPool /></LazyPage>} />
        
        {/* Gmail Setup - Connect Gmail accounts */}
        <Route path="gmail-setup" element={<LazyPage><GmailSetup /></LazyPage>} />

        {/* Logs */}
        <Route path="logs" element={<LazyPage><LogsPage /></LazyPage>} />

        {/* Operations Routes */}
        {/* Revamped dashboard (2026-11-18); the old tabbed page stays at operations/classic-dashboard */}
        <Route path="operations" element={<LazyPage><OpsDashboard /></LazyPage>} />
        <Route path="operations/dashboard" element={<LazyPage><OpsDashboard /></LazyPage>} />
        <Route path="operations/classic-dashboard" element={<LazyPage><Operations /></LazyPage>} />
        <Route path="operations/accounts" element={<LazyPage><AccountsPage /></LazyPage>} />
        <Route path="operations/clients" element={<LazyPage><ClientsPage /></LazyPage>} />
        <Route path="operations/vendors" element={<LazyPage><VendorsPage /></LazyPage>} />
        <Route path="operations/ad-traffic" element={<LazyPage><AdTrafficPage /></LazyPage>} />
        <Route path="operations/survey-dashboards" element={<LazyPage><SurveyDashboardsPage /></LazyPage>} />
        {/* Operations > Projects is the Research Desk list; the flat legacy list lives at /classic.
            Static segments ("classic", "research") outrank the :projectId param route in RR v6/v7. */}
        <Route path="operations/projects" element={<LazyPage><OpsProjectsList /></LazyPage>} />
        <Route path="operations/projects/classic" element={<LazyPage><ProjectsPage /></LazyPage>} />
        <Route path="operations/projects/research/:projectId" element={<LazyPage><OpsProjectSurveys /></LazyPage>} />
        <Route path="operations/projects/research/:projectId/report" element={<LazyPage><OpsProjectReport /></LazyPage>} />
        <Route path="operations/projects/research/:projectId/surveys/:surveyId" element={<LazyPage><OpsSurveySources /></LazyPage>} />
        {/* legacy flat-project routes, untouched: many links point here */}
        <Route path="operations/projects/:projectId" element={<LazyPage><ProjectDetail /></LazyPage>} />
        <Route path="operations/projects/:projectId/qualifications" element={<LazyPage><ProjectQualifications /></LazyPage>} />
        <Route path="operations/ops-projects" element={<Navigate to="/admin/operations/projects" replace />} />
        <Route path="operations/ops-projects/:projectId" element={<RedirectOpsProjectSurveys />} />
        <Route path="operations/ops-projects/:projectId/report" element={<RedirectOpsProjectReport />} />
        <Route path="operations/ops-projects/:projectId/surveys/:surveyId" element={<RedirectOpsSurveySources />} />
        <Route path="operations/survey-pool" element={<LazyPage><SurveyPool /></LazyPage>} />
        <Route path="operations/potential-clients" element={<LazyPage><PotentialClients /></LazyPage>} />
        <Route path="operations/rate-card" element={<LazyPage><RateCard /></LazyPage>} />
        <Route path="operations/yield-management" element={<LazyPage><YieldManagement /></LazyPage>} />
        <Route path="operations/traffic" element={<LazyPage><TrafficPage /></LazyPage>} />
        {/* old Outbound Traffic (CPX callback log) address: removed from the UI, goes to Traffic */}
        <Route path="operations/reports" element={<Navigate to="/admin/operations/traffic" replace />} />
        <Route path="operations/qre" element={<LazyPage><QREPage /></LazyPage>} />

        {/* Vendor Routes */}
        <Route path="vendor" element={<LazyPage><VendorDashboard /></LazyPage>} />
        <Route path="vendor/leads" element={<LazyPage><VendorLeadsPage /></LazyPage>} />
        <Route path="vendor/all" element={<LazyPage><VendorVendorsPage /></LazyPage>} />
        {/* Vendor billing and payments are Finance bills and payments made -- the
            old vendor pages were unconnected mock-ups showing demo data */}
        <Route path="vendor/billing" element={<LazyPage><BillsPage /></LazyPage>} />
        <Route path="vendor/payments" element={<LazyPage><PaymentsPage defaultTab="made" /></LazyPage>} />
        <Route path="vendor/reports" element={<div style={{ padding: "2rem" }}>Vendor Reports (Coming Soon)</div>} />

        {/* HR */}
        <Route path="hr" element={<LazyPage><HR /></LazyPage>} />

        {/* Panel Admin */}
        <Route path="panel-admin" element={<LazyPage><PanelAdminOverview /></LazyPage>} />
        <Route path="panel-admin/members" element={<LazyPage><PanelAdminMembers /></LazyPage>} />
        <Route path="panel-admin/members/:userId" element={<LazyPage><PanelMemberDetail /></LazyPage>} />
        <Route path="panel-admin/recruitment" element={<LazyPage><PanelAdminRecruitment /></LazyPage>} />
        <Route path="panel-admin/profiling" element={<LazyPage><PanelAdminQuality /></LazyPage>} />
        <Route path="panel-admin/rewards" element={<LazyPage><PanelAdminRewards /></LazyPage>} />
        <Route path="panel-admin/settings" element={<LazyPage><PanelSettings /></LazyPage>} />
        {/* old Panel module addresses */}
        <Route path="panel-admin/dashboard" element={<Navigate to="/admin/panel-admin" replace />} />
        <Route path="panel-admin/funnel" element={<Navigate to="/admin/panel-admin?tab=funnel" replace />} />
        <Route path="panel-admin/panelists" element={<Navigate to="/admin/panel-admin/members" replace />} />
        <Route path="panel-admin/suppliers" element={<Navigate to="/admin/panel-admin/recruitment?tab=suppliers" replace />} />
        <Route path="panel-admin/traffic" element={<Navigate to="/admin/panel-admin/recruitment?tab=traffic" replace />} />

        {/* Projects - Project Management */}
        {/* the old standalone Projects page duplicated Operations > Projects */}
        <Route path="projects" element={<Navigate to="/admin/operations/projects" replace />} />

        {/* Support - Ticket Management */}
        <Route path="support" element={<LazyPage><Support /></LazyPage>} />

        {/* AI - Decision engine approvals queue */}
        <Route path="ai/approvals" element={<LazyPage><AIApprovals /></LazyPage>} />
        {/* CRM plan 3.1 - the one Review Queue */}
        <Route path="review-queue" element={<LazyPage><ReviewQueue /></LazyPage>} />
        <Route path="command-centre" element={<LazyPage><CommandCentre /></LazyPage>} />
        <Route path="dashboards/:module" element={<LazyPage><CommandCentre /></LazyPage>} />

        {/* CRM - Canonical spine dashboards */}
        <Route path="crm" element={<LazyPage><CrmDashboard /></LazyPage>} />
        <Route path="crm/pipeline" element={<LazyPage><Pipeline /></LazyPage>} />
        <Route path="crm/accounts" element={<LazyPage><AccountTimeline /></LazyPage>} />
        <Route path="crm/accounts/:accountId" element={<LazyPage><Account360 /></LazyPage>} />
        {/* Owner 2026-12-05: Sales Leads is the one list of people; CRM > Leads was an old copy. */}
        <Route path="crm/leads" element={<Navigate to="/admin/sales/leads" replace />} />
        <Route path="crm/tasks" element={<LazyPage><CrmTasks /></LazyPage>} />
        <Route path="crm/reports" element={<LazyPage><CrmReports /></LazyPage>} />

        {/* Surveys - revenue intelligence */}
        <Route path="surveys/revenue" element={<LazyPage><SurveyRevenue /></LazyPage>} />

        {/* Unknown admin pages stay inside the app instead of bouncing to login */}
        <Route path="*" element={<LazyPage><NotFound /></LazyPage>} />
      </Route>

      {/* Catch all */}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </>
  )
}

export default App
