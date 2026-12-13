/**
 * AI Lead Database
 * Path: /admin/campaign/ai-leads
 * Light theme matching app styling
 */

import React, { useState, useEffect, useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { API_BASE_URL } from "../../../config";
import "./AILeads.css";
import { buildApiUrl } from "../../../config"
import { confirmAction, notify } from "../../../utils/notify"
import { authFetch } from "../../../utils/api"
import LeadTable from "../../../components/leads/LeadTable"

// ============== FILTER OPTIONS ==============

// LinkedIn Seniority Levels (matches LinkedIn Sales Navigator)
const SENIORITY_OPTIONS = [
  "Owner",
  "Founder",
  "CXO",
  "Partner",
  "VP",
  "Director",
  "Manager",
  "Senior",
  "Entry",
  "Training",
  "Unpaid"
];
const DEPARTMENT_OPTIONS = ["Sales", "Marketing", "Engineering", "Operations", "Finance", "HR", "Product", "Other"];
const PERSONA_OPTIONS = ["Decision Maker", "Influencer", "Gatekeeper", "Practitioner"];
const COMPANY_SIZE_OPTIONS = ["Startup", "SMB", "Mid-Market", "Enterprise"];

// Countries for web search filter
const COUNTRY_OPTIONS = [
  "United States", "United Kingdom", "Canada", "Australia", "Germany", 
  "France", "India", "Singapore", "UAE", "Netherlands", "Sweden", 
  "Switzerland", "Japan", "South Korea", "Brazil", "Mexico", "Spain",
  "Italy", "China", "Hong Kong", "Indonesia", "Philippines", "Thailand",
  "Vietnam", "Malaysia", "New Zealand", "Ireland", "Belgium", "Austria",
  "Denmark", "Norway", "Finland", "Poland", "Portugal", "South Africa",
  "Israel", "Saudi Arabia", "Turkey", "Russia", "Argentina", "Chile",
  "Colombia", "Peru", "Egypt", "Nigeria", "Kenya", "Other"
];

// Designation presets for web search (can also type custom)
const DESIGNATION_PRESETS = [
  "CEO", "CTO", "CFO", "COO", "CMO", "CRO", "CHRO", "CIO", "CPO",
  "VP Sales", "VP Marketing", "VP Engineering", "VP Product", "VP Operations",
  "Director of Sales", "Director of Marketing", "Director of Engineering",
  "Sales Manager", "Marketing Manager", "Product Manager", "Engineering Manager",
  "Head of Sales", "Head of Marketing", "Head of Growth", "Head of Product",
  "Founder", "Co-Founder", "Owner", "Partner", "Managing Director"
];

function AILeads() {
  const navigate = useNavigate();
  const sessionId = localStorage.getItem("session_id");

  // Data State
  const [leads, setLeads] = useState([]);
  const [rawLeads, setRawLeads] = useState([]);
  const [statistics, setStatistics] = useState(null);
  const [loading, setLoading] = useState(true);
  const [selectedIds, setSelectedIds] = useState(new Set());

  // View State
  const [showFilters, setShowFilters] = useState(false);
  const [sort, setSort] = useState({ by: null, order: null });
  const [totalCount, setTotalCount] = useState(0);
  const [searchQuery, setSearchQuery] = useState("");
  const [currentPage, setCurrentPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);

  // Filters
  const [filters, setFilters] = useState({
    seniority_level: "",
    department: "",
    persona: "",
    company_size: "",
    min_confidence: "",
    title: "",
    location: "",
    industry: "",
    fit_tier: "",
    bounce_recovery: "",
  });

  // Import Modal State
  const [showImportModal, setShowImportModal] = useState(false);
  const [importMethod, setImportMethod] = useState("web-search");
  const [importing, setImporting] = useState(false);
  const [classifying, setClassifying] = useState(false);
  const [importError, setImportError] = useState("");

  // View Mode State - compact vs full table
  const [icpFilter, setIcpFilter] = useState("");
  const [icpOptions, setIcpOptions] = useState([]);

  // Web Search Filters (enhanced with multi-select)
  const [webSearchDesignation, setWebSearchDesignation] = useState("");
  const [webSearchCountries, setWebSearchCountries] = useState([]); // Multi-select
  const [webSearchSeniorities, setWebSearchSeniorities] = useState([]); // Multi-select
  const [webSearchIndustry, setWebSearchIndustry] = useState(""); // Industry/vertical filter
  const [webSearchCustomQuery, setWebSearchCustomQuery] = useState(""); // Additional search criteria
  // Note: No target count - job runs continuously until stopped
  const [webSearchProgress, setWebSearchProgress] = useState(null);
  const [webSearchJobId, setWebSearchJobId] = useState(null); // Background job ID
  const [deletingAllLeads, setDeletingAllLeads] = useState(false);
  
  // Gmail Import State (Issue 7)
  const [gmailAccounts, setGmailAccounts] = useState([]);
  const [selectedGmailAccounts, setSelectedGmailAccounts] = useState([]);
  const [gmailMaxEmails, setGmailMaxEmails] = useState(100);
  const [gmailSegments, setGmailSegments] = useState([]);
  const [selectedGmailSegments, setSelectedGmailSegments] = useState([]);
  const [gmailImporting, setGmailImporting] = useState(false);
  const [enrichmentPhases, setEnrichmentPhases] = useState({
    basic: true,    // Email, Full Name
    names: true,    // First Name, Last Name
    company: true,  // Company Name
    domain: true    // Domain from email
  });
  const [gmailImportProgress, setGmailImportProgress] = useState(null);

  // Search Control State (Global pause, circuit breaker, emergency stop)
  const [searchControl, setSearchControl] = useState({
    global_paused: false,
    paused_reason: "",
    circuit_breaker_open: false,
    consecutive_errors: 0,
    last_error: null,
    auto_resume_disabled: false,
    active_jobs_count: 0
  });
  const [searchControlLoading, setSearchControlLoading] = useState(false);
  const [allJobs, setAllJobs] = useState([]);
  // Gmail segment options
  const GMAIL_SEGMENT_OPTIONS = [
    { id: "promotional", name: "Promotional" },
    { id: "outreach", name: "Outreach" },
    { id: "discovery", name: "Discovery" },
    { id: "presentation", name: "Presentation" },
    { id: "rfq_pricing", name: "RFQ & Pricing" },
    { id: "negotiation", name: "Negotiation" },
    { id: "invoice", name: "Invoice" },
    { id: "banking", name: "Banking" },
    { id: "others", name: "Others" },
  ];

  // ============== FETCH DATA ==============

  const fetchLeads = useCallback(async () => {
    try {
      const params = new URLSearchParams();
      if (searchQuery) params.append("search", searchQuery);
      if (filters.seniority_level) params.append("seniority_level", filters.seniority_level);
      if (filters.department) params.append("department", filters.department);
      if (filters.persona) params.append("persona", filters.persona);
      if (filters.company_size) params.append("company_size", filters.company_size);
      if (filters.min_confidence) params.append("min_confidence", filters.min_confidence);
      if (filters.title) params.append("title", filters.title);
      if (filters.location) params.append("location", filters.location);
      if (filters.industry) params.append("industry", filters.industry);
      if (filters.fit_tier) params.append("fit_tier", filters.fit_tier);
      if (filters.basket) params.append("basket", filters.basket);
      if (filters.bounce_recovery) params.append("bounce_recovery_status", "needs_human_intervention");
      
      // The AI Database is every record that is neither a Lead (two-way
      // mail) nor a Contact (pipeline stage); the server owns that split.
      params.append("view", "ai_database");
      if (sort.by) { params.append("sort_by", sort.by); params.append("sort_order", sort.order); }

      params.append("page", currentPage);
      params.append("limit", 100);

      const res = await authFetch(buildApiUrl(`/leads?${params.toString()}`), {
        headers: { Authorization: sessionId },
      });

      if (!res.ok) throw new Error("Failed to fetch leads");
      const data = await res.json();
      setLeads(data.leads || []);
      setTotalPages(data.pages || 1);
      setTotalCount(data.total || 0);
    } catch (err) {
      console.error("Error fetching leads:", err);
    }
  }, [filters, currentPage, searchQuery, sessionId, sort]);

  const fetchRawLeads = useCallback(async () => {
    try {
      const res = await authFetch(buildApiUrl(`/leads/raw`), {
        headers: { Authorization: sessionId },
      });
      if (!res.ok) throw new Error("Failed to fetch raw leads");
      const data = await res.json();
      setRawLeads(data.leads || []);
    } catch (err) {
      console.error("Error fetching raw leads:", err);
    }
  }, [sessionId]);

  // Fetch ICP options for filter dropdown
  useEffect(() => {
    authFetch(buildApiUrl('/leads/icps'), { headers: { Authorization: sessionId } })
      .then(r => r.ok ? r.json() : { icps: [] })
      .then(d => setIcpOptions(d.icps || []))
      .catch(() => {});
  }, [sessionId]);

  const fetchStatistics = useCallback(async () => {
    try {
      const res = await authFetch(buildApiUrl(`/leads/statistics`), {
        headers: { Authorization: sessionId },
      });
      if (!res.ok) throw new Error("Failed to fetch statistics");
      const data = await res.json();
      setStatistics(data);
    } catch (err) {
      console.error("Error fetching statistics:", err);
    }
  }, [sessionId]);

  // Fetch Gmail accounts
  const fetchGmailAccounts = useCallback(async () => {
    try {
      const res = await authFetch(buildApiUrl(`/leads/gmail/accounts`), {
        headers: { Authorization: sessionId },
      });
      if (!res.ok) return;
      const data = await res.json();
      setGmailAccounts(data.accounts || []);
    } catch (err) {
      console.error("Error fetching Gmail accounts:", err);
    }
  }, [sessionId]);

  // Fetch Gmail segments with counts
  const fetchGmailSegments = useCallback(async () => {
    try {
      const res = await authFetch(buildApiUrl(`/leads/gmail/segments`), {
        headers: { Authorization: sessionId },
      });
      if (!res.ok) return;
      const data = await res.json();
      setGmailSegments(data.segments || []);
    } catch (err) {
      console.error("Error fetching Gmail segments:", err);
    }
  }, [sessionId]);

  // Fetch Search Control status (global pause, circuit breaker, etc.)
  const fetchSearchControl = useCallback(async () => {
    try {
      const res = await authFetch(buildApiUrl(`/leads/import/web-search/control`), {
        headers: { Authorization: sessionId },
      });
      if (!res.ok) return;
      const data = await res.json();
      setSearchControl(data);
    } catch (err) {
      console.error("Error fetching search control:", err);
    }
  }, [sessionId]);

  // Fetch all web search jobs
  const fetchAllJobs = useCallback(async () => {
    try {
      const res = await authFetch(buildApiUrl(`/leads/import/web-search/jobs?limit=20`), {
        headers: { Authorization: sessionId },
      });
      if (!res.ok) return;
      const data = await res.json();
      setAllJobs(data.jobs || []);
    } catch (err) {
      console.error("Error fetching jobs:", err);
    }
  }, [sessionId]);

  // Emergency stop all jobs
  const handleStopAllJobs = async () => {
    if (!(await confirmAction("🚨 EMERGENCY STOP: This will stop ALL running web search jobs. Continue?"))) {
      return;
    }
    setSearchControlLoading(true);
    try {
      const res = await authFetch(buildApiUrl(`/leads/import/web-search/stop-all`), {
        method: "POST",
        headers: { Authorization: sessionId },
      });
      const data = await res.json();
      notify(data.message || "All jobs stopped");
      fetchSearchControl();
      fetchAllJobs();
      if (window.webSearchPollInterval) {
        clearInterval(window.webSearchPollInterval);
      }
      setWebSearchProgress(null);
    } catch (err) {
      notify("Failed to stop jobs: " + err.message);
    } finally {
      setSearchControlLoading(false);
    }
  };

  // Pause global search
  const handlePauseSearch = async () => {
    setSearchControlLoading(true);
    try {
      const res = await authFetch(buildApiUrl(`/leads/import/web-search/control/pause`), {
        method: "POST",
        headers: { Authorization: sessionId },
      });
      await res.json();
      fetchSearchControl();
    } catch (err) {
      console.error("Failed to pause:", err);
    } finally {
      setSearchControlLoading(false);
    }
  };

  // Resume global search
  const handleResumeSearch = async () => {
    setSearchControlLoading(true);
    try {
      const res = await authFetch(buildApiUrl(`/leads/import/web-search/control/resume`), {
        method: "POST",
        headers: { Authorization: sessionId },
      });
      await res.json();
      fetchSearchControl();
    } catch (err) {
      console.error("Failed to resume:", err);
    } finally {
      setSearchControlLoading(false);
    }
  };

  useEffect(() => {
    // PHASED LOADING: Load data progressively for faster perceived performance
    // Phase 1: Load leads table immediately (most important for user)
    const loadPhase1 = async () => {
      setLoading(true);
      await fetchLeads();
      setLoading(false);
    };
    
    // Phase 2: Load secondary data after a small delay (non-blocking)
    const loadPhase2 = () => {
      // Use setTimeout to yield to the main thread and let UI render first
      setTimeout(() => {
        fetchRawLeads();
      }, 100);
      
      setTimeout(() => {
        fetchStatistics();
      }, 200);
      
      setTimeout(() => {
        fetchGmailAccounts();
      }, 300);
      
      // Also fetch search control status
      setTimeout(() => {
        fetchSearchControl();
        fetchAllJobs();
      }, 400);

      // Silently backfill ICP basket classification for existing unclassified leads.
      // bulk-classify is a no-op if all leads are already classified.
      setTimeout(async () => {
        try {
          const sid = localStorage.getItem("session_id");
          const res = await authFetch(buildApiUrl("/leads/bulk-classify"), {
            method: "POST",
            headers: { "Content-Type": "application/json", Authorization: sid },
          });
          if (res.ok) {
            const data = await res.json();
            if (data.classified > 0 || data.stage_stamped > 0) {
              // New leads were classified — refresh table
              setTimeout(() => fetchLeads(), 300);
            }
          }
        } catch (e) {
          // Silent fail — non-critical background operation
        }
      }, 800);
    };
    
    loadPhase1();
    loadPhase2();
  }, []);

  // A new filter, search or sort starts again from page 1. This used to sit
  // in the fetch effect below with currentPage among its dependencies, so
  // every page change reset itself to page 1 and Next never went anywhere.
  useEffect(() => {
    setCurrentPage(1);
  }, [filters, searchQuery, sort]);

  useEffect(() => {
    if (!loading) fetchLeads();
  }, [fetchLeads]);

  // ============== IMPORT HANDLER ==============

  const handleImport = async () => {
    setImporting(true);
    setImportError("");

    const parseResponse = async (res) => {
      const ct = res.headers.get("content-type") || "";
      if (ct.includes("application/json")) {
        return res.json();
      }
      const text = await res.text();
      // If the response is HTML (e.g. a Cloudflare 524/502 error page), show a friendly message
      if (text.trimStart().startsWith("<")) {
        const status = res.status;
        if (status === 524 || status === 522) {
          return { detail: `Server timeout (${status}) — the backend took too long to respond. Please try again in a moment.` };
        }
        return { detail: `Unexpected server response (HTTP ${status}). The server may be temporarily unavailable.` };
      }
      return { detail: text || res.statusText };
    };
    
    try {
      let res;
      
      if (importMethod === "web-search") {
        // New enhanced web search with multi-select - runs as background job
        const hasDesignation = webSearchDesignation.trim();
        const hasCountries = webSearchCountries.length > 0;
        const hasSeniorities = webSearchSeniorities.length > 0;
        const hasIndustry = webSearchIndustry.trim();
        const hasCustomQuery = webSearchCustomQuery.trim();
        
        if (!hasDesignation && !hasCountries && !hasSeniorities && !hasIndustry && !hasCustomQuery) {
          setImportError("Please enter at least one filter (Designation, Country, Seniority, Industry, or Custom Criteria)");
          setImporting(false);
          return;
        }
        
        setWebSearchProgress({ status: "Starting background search...", found: 0, imported: 0 });
        
        // Parse industries from comma-separated input
        const industries = webSearchIndustry ? webSearchIndustry.split(",").map(i => i.trim()).filter(Boolean) : [];
        
        res = await authFetch(buildApiUrl(`/leads/import/web-search`), {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: sessionId },
          body: JSON.stringify({
            designation: webSearchDesignation,
            countries: webSearchCountries,
            seniorities: webSearchSeniorities,
            industries: industries,
            custom_query: webSearchCustomQuery
          }),
        });
        
        const jobData = await parseResponse(res);
        if (!res.ok) {
          throw new Error(jobData.detail || "Failed to start search job");
        }
        
        const jobResult = jobData;
        
        if (jobResult.success && jobResult.job_id) {
          // Store job ID and start polling for status
          setWebSearchJobId(jobResult.job_id);
          setWebSearchProgress({ 
            status: "running", 
            job_id: jobResult.job_id,
            found: 0, 
            imported: 0,
            classified: 0,
            emails_found: 0,
            progress_percent: 0
          });
          
          // Start polling interval for status updates
          const pollInterval = setInterval(async () => {
            try {
              const statusRes = await authFetch(
                buildApiUrl(`/leads/import/web-search/status/${jobResult.job_id}`),
                { headers: { Authorization: sessionId } }
              );
              
              if (statusRes.ok) {
                const status = await statusRes.json();
                setWebSearchProgress({
                  status: status.status,
                  job_id: status.job_id,
                  found: status.total_found,
                  imported: status.total_imported,
                  duplicates: status.total_duplicates,
                  classified: status.total_classified,
                  emails_found: status.emails_found,
                  progress_percent: status.progress_percent,
                  current_query: status.current_query,
                  leads_today: status.leads_today,
                  daily_limit: status.daily_limit,
                  errors: status.errors
                });
                
                // Refresh leads list periodically
                if (status.total_imported > 0 && status.total_imported % 50 === 0) {
                  fetchRawLeads();
                  fetchStatistics();
                }
                
                // Stop polling if job is done
                if (["completed", "stopped", "failed", "api_error", "paused"].includes(status.status)) {
                  clearInterval(pollInterval);
                  setImporting(false);
                  fetchRawLeads();
                  fetchStatistics();
                  fetchSearchControl(); // Refresh control panel status
                  
                  if (status.status === "completed") {
                    notify(`✅ Search completed! Imported ${status.total_imported} leads, found ${status.emails_found} emails.`);
                  } else if (status.status === "stopped") {
                    notify(`⏹️ Search stopped. Imported ${status.total_imported} leads so far.`);
                  } else if (status.status === "api_error") {
                    notify(`🔴 API Error: Check your Google CSE/Anthropic API keys in Settings. Imported ${status.total_imported} leads before error.`);
                  } else if (status.status === "paused") {
                    // Don't alert for paused - user can see in control panel
                  }
                }
              }
            } catch (pollError) {
              console.error("Error polling status:", pollError);
            }
          }, 2000); // Poll every 2 seconds
          
          // Store interval ID for cleanup
          window.webSearchPollInterval = pollInterval;
          
          // Don't close modal - keep it open to show progress
          return;
        } else {
          throw new Error(jobResult.message || "Failed to start search job");
        }
      }

      const resultData = await parseResponse(res);
      if (!res.ok) {
        throw new Error(resultData.detail || `Import failed (HTTP ${res.status})`);
      }

      const result = resultData;
      notify(result.message || `Imported ${result.imported} leads`);
      resetImportModal();
      fetchRawLeads();
      fetchStatistics();
    } catch (err) {
      setImportError(err.message);
      setWebSearchProgress(null);
    } finally {
      setImporting(false);
    }
  };

  // Reset import modal state
  const resetImportModal = () => {
    // Clean up polling interval if exists
    if (window.webSearchPollInterval) {
      clearInterval(window.webSearchPollInterval);
      window.webSearchPollInterval = null;
    }
    setShowImportModal(false);
    setWebSearchDesignation("");
    setWebSearchCountries([]);
    setWebSearchSeniorities([]);
    setWebSearchProgress(null);
    setWebSearchJobId(null);
    setImportError("");
    // Reset Gmail/Email state
    setSelectedGmailAccounts([]);
    setSelectedGmailSegments([]);
    setGmailMaxEmails(100);
    setGmailImporting(false);
    setGmailImportProgress(null);
    setEnrichmentPhases({ basic: true, names: true, company: true, domain: true });
  };

  // Bulk transfer selected leads to Contacts
  const handleBulkTransferToContacts = async () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0) {
      notify("Please select leads to transfer");
      return;
    }
    if (!(await confirmAction(`Transfer ${ids.length} lead(s) to Contacts (discovery_call stage)?`))) {
      return;
    }
    let successCount = 0;
    let failCount = 0;
    for (const id of ids) {
      try {
        const res = await authFetch(buildApiUrl(`/leads/${id}/move-to-contacts`), {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: sessionId },
          body: JSON.stringify({ stage: "discovery_call" }),
        });
        if (res.ok) successCount++;
        else failCount++;
      } catch {
        failCount++;
      }
    }
    notify(`✅ ${successCount} lead(s) moved to Contacts${failCount > 0 ? `, ${failCount} failed` : ""}.`);
    setSelectedIds(new Set());
    fetchLeads();
  };

  // Bulk transfer selected leads to Vendor Leads
  const handleBulkTransferToVendorLeads = async () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0) {
      notify("Please select leads to transfer");
      return;
    }
    
    if (!(await confirmAction(`Transfer ${ids.length} lead(s) to Vendor Leads for qualification?`))) {
      return;
    }
    
    try {
      const res = await authFetch(buildApiUrl(`/vendor-leads/bulk-transfer-from-ai-database`), {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: sessionId,
        },
        body: JSON.stringify({ lead_ids: ids }),
      });
      
      if (!res.ok) {
        const error = await res.json();
        throw new Error(error.detail || "Transfer failed");
      }
      
      const result = await res.json();
      notify(`\u2705 ${result.transferred_count} lead(s) transferred to Vendor Leads!`);
      setSelectedIds(new Set());
      fetchLeads();
    } catch (err) {
      notify("Error: " + err.message);
    }
  };

  // Delete all leads
  const handleDeleteAllLeads = async () => {
    if (!(await confirmAction("⚠️ WARNING: This will delete ALL leads from the database!\n\nAre you absolutely sure you want to delete ALL leads? This action cannot be undone."))) {
      return;
    }
    
    // Double confirmation for safety
    if (!(await confirmAction("🚨 FINAL CONFIRMATION 🚨\n\nYou are about to delete ALL leads including:\n• Web Search leads\n• CSV imports\n• Email imports\n• All classified leads\n\nClick OK to proceed with deletion."))) {
      return;
    }
    
    setDeletingAllLeads(true);
    try {
      const res = await authFetch(buildApiUrl(`/leads/all`), {
        method: "DELETE",
        headers: { Authorization: sessionId },
      });
      
      if (!res.ok) {
        const error = await res.json();
        throw new Error(error.detail || "Delete failed");
      }
      
      const result = await res.json();
      notify(`✅ ${result.message}`);
      fetchRawLeads();
      fetchLeads();
      fetchStatistics();
    } catch (err) {
      notify("Error: " + err.message);
    } finally {
      setDeletingAllLeads(false);
    }
  };

  // Email extraction and enrichment handler (from MongoDB stored emails)
  const handleGmailImport = async () => {
    setGmailImporting(true);
    setImportError("");
    setGmailImportProgress({ status: "running", progress: 0, extracted: 0, enriched: 0, duplicates: 0 });
    
    try {
      const res = await authFetch(buildApiUrl(`/leads/emails/extract`), {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: sessionId },
        body: JSON.stringify({
          account_emails: selectedGmailAccounts.length > 0 ? selectedGmailAccounts : null,
          max_emails: gmailMaxEmails,
          segments: selectedGmailSegments.length > 0 ? selectedGmailSegments : null,
          enrichment_phases: enrichmentPhases
        }),
      });
      
      if (!res.ok) {
        const ct = res.headers.get("content-type") || "";
        if (ct.includes("application/json")) {
          const error = await res.json();
          throw new Error(error.detail || "Lead extraction failed");
        }
        const text = await res.text();
        if (text.trimStart().startsWith("<")) {
          throw new Error(`Server timeout (HTTP ${res.status}) — please try again in a moment.`);
        }
        throw new Error(text || "Lead extraction failed");
      }
      
      const result = await res.json();
      setGmailImportProgress({
        status: "complete",
        progress: 100,
        extracted: result.leads_extracted || 0,
        enriched: result.leads_enriched || 0,
        duplicates: result.duplicates || 0
      });
      
      // Show success message after a brief delay
      setTimeout(() => {
        resetImportModal();
        fetchRawLeads();
        fetchLeads();
        fetchStatistics();
      }, 1500);
    } catch (err) {
      setImportError(err.message);
      setGmailImportProgress(null);
    } finally {
      setGmailImporting(false);
    }
  };

  // ============== CLASSIFY HANDLER ==============

  const handleBulkICP = async () => {
    setClassifying(true);
    try {
      const res = await authFetch(buildApiUrl(`/leads/bulk-classify`), {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: sessionId },
      });
      if (!res.ok) throw new Error("Bulk ICP classify failed");
      const result = await res.json();
      notify(result.message);
      setTimeout(() => { fetchLeads(); fetchStatistics(); }, 1500);
    } catch (err) {
      notify("ICP classify error: " + err.message);
    } finally {
      setClassifying(false);
    }
  };


  // ============== SELECTION ==============

  const toggleSelectAll = () => {
    const currentList = getDisplayLeads();
    if (selectedIds.size === currentList.length) {
      setSelectedIds(new Set());
    } else {
      setSelectedIds(new Set(currentList.map(l => l._id)));
    }
  };

  const toggleSelect = (id) => {
    const newSet = new Set(selectedIds);
    if (newSet.has(id)) newSet.delete(id);
    else newSet.add(id);
    setSelectedIds(newSet);
  };

  // ============== FILTER HANDLERS ==============

  const handleFilterChange = (key, value) => {
    setFilters(prev => ({ ...prev, [key]: value }));
    setCurrentPage(1);
  };

  const clearFilters = () => {
    setFilters({
      seniority_level: "",
      department: "",
      persona: "",
      company_size: "",
      min_confidence: "",
      title: "",
      location: "",
      industry: "",
      fit_tier: "",
      bounce_recovery: "",
    });
    setSearchQuery("");
    setCurrentPage(1);
  };

  // ============== GET DISPLAY DATA ==============

  const getDisplayLeads = () => {
    let filtered = leads;
    if (icpFilter) {
      // Support both legacy icp_segment (string) and new icp_tags (array)
      filtered = filtered.filter(l => {
        const tags = l.icp_tags || (l.icp_segment ? [l.icp_segment] : []);
        return tags.includes(icpFilter);
      });
    }
    return filtered;
  };

  const displayLeads = getDisplayLeads();

  // ============== HELPER FUNCTIONS ==============

  // ============== RENDER ==============

  if (loading) {
    return (
      <div className="ai-leads-page">
        <div className="loading-container">
          <div className="loading-spinner"></div>
          <span>Loading leads…</span>
        </div>
      </div>
    );
  }

  return (
    <div className="ai-leads-page">
      {/* Page Header */}
      <div className="page-header">
        <div className="header-left">
          <h1 className="cx-page-title">🤖 AI Database</h1>
          <p className="subtitle">Search the web or Gmail for new leads. Set the ICP on the Campaign page.</p>
        </div>
        <div className="header-actions">
          <button className="btn btn-outline" onClick={() => navigate(-1)}>
            ← Back
          </button>
          <button className="btn btn-primary" onClick={() => navigate("/admin/campaign?tab=upload")}>
            Upload CSV or Excel
          </button>
          <button className="btn btn-outline" onClick={() => setShowImportModal(true)}>
            Find leads
          </button>
          <button
            className="btn btn-outline"
            onClick={() => handleBulkICP()}
            disabled={classifying}
            title="Score the leads that have no score yet. The result is a suggestion; the ICP column decides."
          >
            {classifying ? "⏳ Working..." : "Suggest ICPs"}
          </button>
        </div>
      </div>

      {/* Selection Bar */}
      {selectedIds.size > 0 && (
        <div className="selection-bar">
          <span>{selectedIds.size} lead(s) selected</span>
          <button className="btn btn-sm" onClick={handleBulkTransferToContacts} style={{ backgroundColor: "#e8910a", color: "#fff", borderColor: "#e8910a" }}>
            👤 Transfer to Contacts
          </button>
          <button className="btn btn-sm btn-success" onClick={handleBulkTransferToVendorLeads} style={{ backgroundColor: "#22c55e", borderColor: "#22c55e" }}>
            🎯 Transfer to Vendor Leads
          </button>
          <button className="btn btn-sm btn-outline" onClick={() => setSelectedIds(new Set())}>
            ✕ Clear
          </button>
        </div>
      )}

      {/* Data Table — the shared Sales lead table; always mounted so the
          search box keeps focus while rows reload */}
      <LeadTable
        leads={displayLeads}
        columns={["lead", "email", "company", "icp", "fit", "persona", "reply", "status"]}
        storageKey="ai_database_col_widths"
        onRowClick={lead => navigate(`/admin/campaign/ai-leads/${lead._id}`)}
        onStatusUpdated={(id, status) => setLeads(prev => prev.map(l => l._id === id ? { ...l, lead_status: status } : l))}
        selection={{
          isSelected: id => selectedIds.has(id),
          onToggle: toggleSelect,
          onToggleAll: toggleSelectAll,
          allSelected: selectedIds.size === displayLeads.length && displayLeads.length > 0,
        }}
        sort={sort}
        onSort={(by, order) => { setSort({ by, order }); setCurrentPage(1); }}
        toolbar={
          <>
            <input
              type="text"
              placeholder="Search name, email, company…"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{ minWidth: 240 }}
              aria-label="Search AI Database"
            />
            <button type="button" className={`toolbar-btn ${showFilters ? "active" : ""}`}
                    onClick={() => setShowFilters(v => !v)} aria-expanded={showFilters}>
              Filters ▾
            </button>
            <span style={{ color: "#6f6f6f", fontSize: "0.85rem" }}>{totalCount.toLocaleString()} records</span>
          </>
        }
        filterPanel={showFilters && (
          <div className="lead-table-filters">
            {/* Designation / Job Title */}
            <input
              type="text"
              className="filter-select"
              placeholder="Designation..."
              value={filters.title}
              onChange={(e) => handleFilterChange("title", e.target.value)}
              style={{ minWidth: "130px" }}
            />
            {/* Location / Country */}
            <select
              className="filter-select"
              value={filters.location}
              onChange={(e) => handleFilterChange("location", e.target.value)}
            >
              <option value="">All Countries</option>
              {COUNTRY_OPTIONS.map(opt => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
            {/* Seniority */}
            <select
              className="filter-select"
              value={filters.seniority_level}
              onChange={(e) => handleFilterChange("seniority_level", e.target.value)}
            >
              <option value="">All Seniority</option>
              {SENIORITY_OPTIONS.map(opt => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
            {/* Department */}
            <select
              className="filter-select"
              value={filters.department}
              onChange={(e) => handleFilterChange("department", e.target.value)}
            >
              <option value="">All Departments</option>
              {DEPARTMENT_OPTIONS.map(opt => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
            {/* Company Size */}
            <select
              className="filter-select"
              value={filters.company_size}
              onChange={(e) => handleFilterChange("company_size", e.target.value)}
            >
              <option value="">All Sizes</option>
              {COMPANY_SIZE_OPTIONS.map(opt => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
            {/* Industry */}
            <input
              type="text"
              className="filter-select"
              placeholder="Industry..."
              value={filters.industry}
              onChange={(e) => handleFilterChange("industry", e.target.value)}
              style={{ minWidth: "120px" }}
            />
            {/* Persona */}
            <select
              className="filter-select"
              value={filters.persona}
              onChange={(e) => handleFilterChange("persona", e.target.value)}
            >
              <option value="">All Personas</option>
              {PERSONA_OPTIONS.map(opt => (
                <option key={opt} value={opt}>{opt}</option>
              ))}
            </select>
            {/* Fit Tier */}
            <select
              className="filter-select"
              value={filters.fit_tier}
              onChange={(e) => handleFilterChange("fit_tier", e.target.value)}
            >
              <option value="">All Tiers</option>
              <option value="1">🔥 Tier 1 — Hot</option>
              <option value="2">☀️ Tier 2 — Warm</option>
              <option value="3">❄️ Tier 3 — Cold</option>
            </select>
            {/* ICP Segment */}
            <select
              className="filter-select"
              value={icpFilter}
              onChange={(e) => setIcpFilter(e.target.value)}
            >
              <option value="">All ICP Segments</option>
              {icpOptions.map(icp => (
                <option key={icp.slug} value={icp.slug}>{icp.name}</option>
              ))}
              <option value="unknown">Unknown</option>
            </select>
            {/* Human Review Filter */}
            <select
              className="filter-select"
              value={filters.bounce_recovery}
              onChange={(e) => handleFilterChange("bounce_recovery", e.target.value)}
            >
              <option value="">All Statuses</option>
              <option value="1">⚠️ Needs Human Review</option>
            </select>
            <button className="btn btn-outline btn-sm" onClick={() => { clearFilters(); setIcpFilter(""); }}>
              Clear
            </button>
        
            {/* Delete All Leads Button */}
            <button 
              className="btn btn-danger btn-sm"
              onClick={handleDeleteAllLeads}
              disabled={deletingAllLeads}
              style={{ marginLeft: "auto", backgroundColor: "#dc2626", color: "white" }}
            >
              {deletingAllLeads ? "⏳ Deleting…" : "🗑️ Delete All Leads"}
            </button>
          </div>
        )}
        empty={
          <div className="empty-state">
            <div className="empty-icon">📋</div>
            <h2>No leads found</h2>
            <p>Import some leads to get started.</p>
            <button className="btn btn-primary" onClick={() => setShowImportModal(true)}>
              📥 Import Leads
            </button>
          </div>
        }
      />

      {/* Pagination */}
      {totalPages > 1 && (
        <div className="pagination-bar">
          <button 
            className="btn btn-outline btn-sm"
            disabled={currentPage === 1} 
            onClick={() => setCurrentPage(p => p - 1)}
          >
            ← Previous
          </button>
          <span className="page-info">Page {currentPage} of {totalPages}</span>
          <button 
            className="btn btn-outline btn-sm"
            disabled={currentPage === totalPages} 
            onClick={() => setCurrentPage(p => p + 1)}
          >
            Next →
          </button>
        </div>
      )}

      {/* Import Modal */}
      {showImportModal && (
        <div className="modal-overlay" onClick={() => resetImportModal()}>
          <div className="modal-box modal-large" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h2>Find leads</h2>
              <button className="modal-close-btn" onClick={() => resetImportModal()}>×</button>
            </div>

            <div className="modal-body">
              {/* Import Method Tabs */}
              <div className="import-method-tabs">
                <button 
                  className={`method-tab ${importMethod === "web-search" ? "active" : ""}`}
                  onClick={() => { setImportMethod("web-search"); }}
                >
                  🌐 Web Search
                </button>
                <button 
                  className={`method-tab ${importMethod === "gmail" ? "active" : ""}`}
                  onClick={() => { setImportMethod("gmail"); fetchGmailAccounts(); fetchGmailSegments(); }}
                >
                  📧 Gmail
                </button>
              </div>

              {/* Error Display */}
              {importError && (
                <div className="error-alert">{importError}</div>
              )}

              {/* Web Search (Enhanced with Multi-Select Filters) */}
              {importMethod === "web-search" && (
                <div className="import-form">
                  <h3>🔍 Search LinkedIn Profiles</h3>
                  
                  {/* Search Control Panel */}
                  <div style={{
                    marginBottom: "1rem",
                    padding: "0.75rem 1rem",
                    borderRadius: "8px",
                    border: "1px solid " + (searchControl.circuit_breaker_open ? "#fecaca" : searchControl.global_paused ? "#fed7aa" : "#e8e4dc"),
                    backgroundColor: searchControl.circuit_breaker_open ? "#fef2f2" : searchControl.global_paused ? "#fdf4e7" : "#faf9f7"
                  }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
                      <div style={{ display: "flex", alignItems: "center", gap: "0.75rem" }}>
                        {/* Status indicator */}
                        <div style={{ 
                          width: "10px", 
                          height: "10px", 
                          borderRadius: "50%", 
                          backgroundColor: searchControl.circuit_breaker_open ? "#dc2626" : 
                                           searchControl.global_paused ? "#f59e0b" : "#22c55e"
                        }} />
                        <span style={{ fontWeight: "500", color: "#4a4a4a" }}>
                          {searchControl.circuit_breaker_open ? "🔴 Circuit Breaker Open" :
                           searchControl.global_paused ? "⏸️ Search Paused" : "🟢 Search Active"}
                        </span>
                        {searchControl.active_jobs_count > 0 && (
                          <span style={{ 
                            fontSize: "0.875rem", 
                            backgroundColor: "#fdf4e7", 
                            color: "#d17f08", 
                            padding: "0.125rem 0.5rem", 
                            borderRadius: "9999px" 
                          }}>
                            {searchControl.active_jobs_count} job{searchControl.active_jobs_count !== 1 ? 's' : ''} active
                          </span>
                        )}
                      </div>
                      
                      <div style={{ display: "flex", gap: "0.5rem" }}>
                        {/* Pause/Resume Toggle */}
                        {searchControl.global_paused || searchControl.circuit_breaker_open ? (
                          <button
                            className="btn btn-sm"
                            style={{ backgroundColor: "#22c55e", color: "white", padding: "0.25rem 0.75rem" }}
                            onClick={handleResumeSearch}
                            disabled={searchControlLoading}
                          >
                            ▶️ Resume
                          </button>
                        ) : (
                          <button
                            className="btn btn-sm"
                            style={{ backgroundColor: "#f59e0b", color: "white", padding: "0.25rem 0.75rem" }}
                            onClick={handlePauseSearch}
                            disabled={searchControlLoading}
                          >
                            ⏸️ Pause
                          </button>
                        )}
                        
                        {/* Emergency Stop */}
                        <button
                          className="btn btn-sm"
                          style={{ backgroundColor: "#dc2626", color: "white", padding: "0.25rem 0.75rem" }}
                          onClick={handleStopAllJobs}
                          disabled={searchControlLoading || searchControl.active_jobs_count === 0}
                          title="Stop all running jobs immediately"
                        >
                          🚨 Stop All
                        </button>
                      </div>
                    </div>
                    
                    {/* Error message if circuit breaker tripped */}
                    {searchControl.circuit_breaker_open && searchControl.last_error && (
                      <div style={{ 
                        marginTop: "0.5rem", 
                        padding: "0.5rem", 
                        backgroundColor: "#fee2e2", 
                        borderRadius: "4px",
                        fontSize: "0.875rem",
                        color: "#991b1b"
                      }}>
                        <strong>Error:</strong> {searchControl.last_error.message || "API errors detected"}
                        <br />
                        <small>After {searchControl.consecutive_errors} consecutive errors, the circuit breaker tripped. Click Resume to reset.</small>
                      </div>
                    )}
                    
                    {/* Paused reason */}
                    {searchControl.global_paused && searchControl.paused_reason && !searchControl.circuit_breaker_open && (
                      <div style={{ 
                        marginTop: "0.5rem", 
                        fontSize: "0.875rem",
                        color: "#92400e"
                      }}>
                        Reason: {searchControl.paused_reason}
                      </div>
                    )}
                  </div>
                  
                  <p className="form-hint">
                    Configure filters to search for LinkedIn profiles. The system will search up to 10,000 leads using multiple query combinations.
                  </p>
                  
                  <div className="form-grid">
                    {/* Designation - Open-ended text input with suggestions */}
                    <div className="form-group" style={{ gridColumn: "1 / -1" }}>
                      <label>Designation / Title (multiple, comma-separated)</label>
                      <input
                        type="text"
                        className="form-input"
                        placeholder="e.g., CEO, VP Sales, Director of Marketing"
                        value={webSearchDesignation}
                        onChange={(e) => setWebSearchDesignation(e.target.value)}
                      />
                      <small className="form-hint-small">Enter job titles separated by commas</small>
                    </div>
                    
                    {/* Country / Region - Multi-select checkboxes */}
                    <div className="form-group">
                      <label>Countries / Regions (select multiple)</label>
                      <div className="multi-select-container">
                        <div className="multi-select-header">
                          <span>{webSearchCountries.length} selected</span>
                          {webSearchCountries.length > 0 && (
                            <button type="button" className="clear-btn" onClick={() => setWebSearchCountries([])}>
                              Clear
                            </button>
                          )}
                        </div>
                        <div className="multi-select-options">
                          {COUNTRY_OPTIONS.map(country => (
                            <label key={country} className="checkbox-option">
                              <input
                                type="checkbox"
                                checked={webSearchCountries.includes(country)}
                                onChange={(e) => {
                                  if (e.target.checked) {
                                    setWebSearchCountries([...webSearchCountries, country]);
                                  } else {
                                    setWebSearchCountries(webSearchCountries.filter(c => c !== country));
                                  }
                                }}
                              />
                              <span>{country}</span>
                            </label>
                          ))}
                        </div>
                      </div>
                    </div>
                    
                    {/* Seniority Level - Multi-select checkboxes */}
                    <div className="form-group">
                      <label>Seniority Levels (select multiple)</label>
                      <div className="multi-select-container">
                        <div className="multi-select-header">
                          <span>{webSearchSeniorities.length} selected</span>
                          {webSearchSeniorities.length > 0 && (
                            <button type="button" className="clear-btn" onClick={() => setWebSearchSeniorities([])}>
                              Clear
                            </button>
                          )}
                        </div>
                        <div className="multi-select-options seniority-options">
                          {SENIORITY_OPTIONS.map(seniority => (
                            <label key={seniority} className="checkbox-option">
                              <input
                                type="checkbox"
                                checked={webSearchSeniorities.includes(seniority)}
                                onChange={(e) => {
                                  if (e.target.checked) {
                                    setWebSearchSeniorities([...webSearchSeniorities, seniority]);
                                  } else {
                                    setWebSearchSeniorities(webSearchSeniorities.filter(s => s !== seniority));
                                  }
                                }}
                              />
                              <span>{seniority}</span>
                            </label>
                          ))}
                        </div>
                      </div>
                    </div>
                    
                    {/* Industry / Vertical - Text input with comma-separated values */}
                    <div className="form-group">
                      <label>Industry / Vertical (optional, comma-separated)</label>
                      <input
                        type="text"
                        className="form-input"
                        placeholder="e.g., SaaS, fintech, healthcare"
                        value={webSearchIndustry}
                        onChange={(e) => setWebSearchIndustry(e.target.value)}
                      />
                      <small className="form-hint-small">Enter industries separated by commas. Leave empty to search all industries.</small>
                    </div>
                    
                    {/* Additional Criteria - Text input for custom search terms */}
                    <div className="form-group">
                      <label>Additional Criteria (optional)</label>
                      <input
                        type="text"
                        className="form-input"
                        placeholder="e.g., funded startup, Series B, B2B"
                        value={webSearchCustomQuery}
                        onChange={(e) => setWebSearchCustomQuery(e.target.value)}
                      />
                      <small className="form-hint-small">Add any extra keywords to refine your search</small>
                    </div>
                  </div>
                  
                  {webSearchProgress && (
                    <div className="progress-bar-container" style={{ 
                      marginTop: "1rem", 
                      padding: "1rem", 
                      backgroundColor: webSearchProgress.status === "running" ? "#f0fdf4" : 
                                       webSearchProgress.status === "quota_exceeded" ? "#fef3c7" :
                                       webSearchProgress.status === "api_error" ? "#fef2f2" :
                                       webSearchProgress.status === "completed" ? "#f0fdf4" : "#faf9f7",
                      borderRadius: "8px",
                      border: "1px solid " + (webSearchProgress.status === "api_error" ? "#fecaca" : "#e8e4dc")
                    }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.5rem" }}>
                        <div className="progress-text" style={{ fontWeight: "600", color: webSearchProgress.status === "api_error" ? "#dc2626" : "#4a4a4a" }}>
                          {webSearchProgress.status === "running" && "🔄 "}
                          {webSearchProgress.status === "quota_exceeded" && "⏸️ "}
                          {webSearchProgress.status === "api_error" && "🔴 "}
                          {webSearchProgress.status === "completed" && "✅ "}
                          {webSearchProgress.status === "stopped" && "⏹️ "}
                          {webSearchProgress.status === "api_error" ? "API Error" : 
                           (webSearchProgress.status?.charAt(0).toUpperCase() + webSearchProgress.status?.slice(1) || "Processing…")}
                        </div>
                        {webSearchProgress.job_id && webSearchProgress.status === "running" && (
                          <button
                            className="btn btn-sm"
                            style={{ backgroundColor: "#dc2626", color: "white", padding: "0.25rem 0.75rem" }}
                            onClick={async () => {
                              try {
                                const res = await authFetch(
                                  buildApiUrl(`/leads/import/web-search/stop/${webSearchProgress.job_id}`),
                                  { method: "POST", headers: { Authorization: sessionId } }
                                );
                                if (res.ok) {
                                  if (window.webSearchPollInterval) {
                                    clearInterval(window.webSearchPollInterval);
                                  }
                                }
                              } catch (e) {
                                console.error("Failed to stop job:", e);
                              }
                            }}
                          >
                            ⏹️ Stop
                          </button>
                        )}
                      </div>
                      
                      {/* API Error message */}
                      {webSearchProgress.status === "api_error" && (
                        <div style={{ 
                          marginBottom: "0.75rem", 
                          padding: "0.5rem", 
                          backgroundColor: "#fee2e2", 
                          borderRadius: "4px",
                          fontSize: "0.875rem",
                          color: "#991b1b"
                        }}>
                          API key may be invalid or expired. Check Settings → Google CSE configuration.
                          {webSearchProgress.errors && webSearchProgress.errors.length > 0 && (
                            <div style={{ marginTop: "0.25rem", fontSize: "0.875rem" }}>
                              Last error: {webSearchProgress.errors[webSearchProgress.errors.length - 1]}
                            </div>
                          )}
                        </div>
                      )}
                      
                      {/* Progress Bar */}
                      <div style={{ 
                        width: "100%", 
                        height: "8px", 
                        backgroundColor: "#e8e4dc", 
                        borderRadius: "4px", 
                        overflow: "hidden",
                        marginBottom: "0.75rem"
                      }}>
                        <div style={{ 
                          width: `${webSearchProgress.progress_percent || 0}%`, 
                          height: "100%", 
                          backgroundColor: webSearchProgress.status === "running" ? "#22c55e" : 
                                          webSearchProgress.status === "api_error" ? "#dc2626" :
                                          webSearchProgress.status === "quota_exceeded" ? "#f59e0b" : "#e8910a",
                          transition: "width 0.3s ease"
                        }} />
                      </div>
                      
                      {/* Stats Grid */}
                      <div style={{ 
                        display: "grid", 
                        gridTemplateColumns: "repeat(4, 1fr)", 
                        gap: "0.75rem",
                        fontSize: "0.875rem"
                      }}>
                        <div style={{ textAlign: "center" }}>
                          <div style={{ fontSize: "1.25rem", fontWeight: "700", color: "#15803d" }}>
                            {webSearchProgress.imported || 0}
                          </div>
                          <div style={{ color: "#5c5c5c" }}>Imported</div>
                        </div>
                        <div style={{ textAlign: "center" }}>
                          <div style={{ fontSize: "1.25rem", fontWeight: "700", color: "#a15f06" }}>
                            {webSearchProgress.classified || 0}
                          </div>
                          <div style={{ color: "#5c5c5c" }}>Classified</div>
                        </div>
                        <div style={{ textAlign: "center" }}>
                          <div style={{ fontSize: "1.25rem", fontWeight: "700", color: "#8b5cf6" }}>
                            {webSearchProgress.emails_found || 0}
                          </div>
                          <div style={{ color: "#5c5c5c" }}>Emails</div>
                        </div>
                        <div style={{ textAlign: "center" }}>
                          <div style={{ fontSize: "1.25rem", fontWeight: "700", color: "#5c5c5c" }}>
                            {webSearchProgress.progress_percent || 0}%
                          </div>
                          <div style={{ color: "#5c5c5c" }}>Progress</div>
                        </div>
                      </div>
                      
                      {/* Additional Info */}
                      <div style={{ 
                        marginTop: "0.75rem", 
                        paddingTop: "0.75rem", 
                        borderTop: "1px solid #e8e4dc",
                        fontSize: "0.875rem",
                        color: "#5c5c5c"
                      }}>
                        <div style={{ display: "flex", justifyContent: "space-between" }}>
                          <span>Mode: Continuous (stop manually)</span>
                          <span>Today: {webSearchProgress.leads_today || 0} / {webSearchProgress.daily_limit?.toLocaleString()}</span>
                        </div>
                        {webSearchProgress.current_query && (
                          <div style={{ marginTop: "0.25rem", fontStyle: "italic" }}>
                            Current: {webSearchProgress.current_query}
                          </div>
                        )}
                        {webSearchProgress.status === "quota_exceeded" && (
                          <div style={{ marginTop: "0.5rem", color: "#d97706", fontWeight: "500" }}>
                            ⚠️ Daily API limit reached. Will auto-resume at midnight UTC.
                          </div>
                        )}
                      </div>
                    </div>
                  )}
                  
                  <div className="web-search-info" style={{ marginTop: "1rem", padding: "1rem", backgroundColor: "#fdf4e7", borderRadius: "8px" }}>
                    <p style={{ margin: 0, fontSize: "0.875rem", color: "#d17f08" }}>
                      💡 <strong>Tip:</strong> Configure your Google API key in Settings → Google API Settings.
                      The system will run multiple search queries combining your selections.
                    </p>
                  </div>
                </div>
              )}

              {/* Gmail Import - Extract from MongoDB Emails */}
              {importMethod === "gmail" && (
                <div className="import-form">
                  <h3>📧 Extract Leads from Stored Emails</h3>
                  <p className="form-hint">
                    Emails are already downloaded in the database. Extract contact information and enrich lead data in phases.
                  </p>

                  {/* Gmail Account Selection */}
                  <div className="form-group">
                    <label>Select Email Accounts</label>
                    <div className="multi-select-container">
                      <div className="multi-select-options" style={{ maxHeight: "180px", overflowY: "auto" }}>
                        {gmailAccounts.length === 0 ? (
                          <div style={{ padding: "10px", color: "#888" }}>
                            No email accounts found. Add accounts in Settings.
                          </div>
                        ) : (
                          gmailAccounts.map(account => (
                            <label key={account.email} className="checkbox-option" style={{ 
                              display: "flex", 
                              alignItems: "center", 
                              padding: "8px 12px",
                              borderBottom: "1px solid #eee"
                            }}>
                              <input
                                type="checkbox"
                                checked={selectedGmailAccounts.includes(account.email)}
                                onChange={(e) => {
                                  if (e.target.checked) {
                                    setSelectedGmailAccounts([...selectedGmailAccounts, account.email]);
                                  } else {
                                    setSelectedGmailAccounts(selectedGmailAccounts.filter(a => a !== account.email));
                                  }
                                }}
                              />
                              <span style={{ flex: 1, marginLeft: "8px" }}>
                                <strong>{account.email}</strong>
                                {account.display_name && account.display_name !== account.email.split("@")[0] && (
                                  <span style={{ color: "#5c5c5c", marginLeft: "8px" }}>({account.display_name})</span>
                                )}
                              </span>
                              {account.email_count && (
                                <span style={{ 
                                  backgroundColor: "#e8f4fd", 
                                  color: "#2563eb", 
                                  padding: "2px 8px", 
                                  borderRadius: "12px", 
                                  fontSize: "14px" 
                                }}>
                                  {account.email_count.toLocaleString()} emails
                                </span>
                              )}
                            </label>
                          ))
                        )}
                      </div>
                    </div>
                  </div>

                  {/* Import Progress */}
                  {gmailImportProgress && (
                    <div style={{ 
                      marginTop: "1rem", 
                      padding: "1rem", 
                      backgroundColor: gmailImportProgress.status === "running" ? "#f0fdf4" : "#faf9f7",
                      borderRadius: "8px",
                      border: "1px solid #e8e4dc"
                    }}>
                      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: "0.5rem" }}>
                        <span style={{ fontWeight: "600" }}>
                          {gmailImportProgress.status === "running" ? "🔄 Processing…" : "✅ Complete"}
                        </span>
                        <span style={{ color: "#5c5c5c" }}>{gmailImportProgress.progress || 0}%</span>
                      </div>
                      <div style={{ width: "100%", height: "6px", backgroundColor: "#e8e4dc", borderRadius: "3px" }}>
                        <div style={{ 
                          width: `${gmailImportProgress.progress || 0}%`, 
                          height: "100%", 
                          backgroundColor: "#22c55e", 
                          borderRadius: "3px",
                          transition: "width 0.3s"
                        }} />
                      </div>
                      <div style={{ display: "flex", justifyContent: "space-between", marginTop: "0.5rem", fontSize: "0.875rem", color: "#5c5c5c" }}>
                        <span>Extracted: {gmailImportProgress.extracted || 0}</span>
                        <span>Enriched: {gmailImportProgress.enriched || 0}</span>
                        <span>Duplicates: {gmailImportProgress.duplicates || 0}</span>
                      </div>
                    </div>
                  )}

                  {/* Gmail-specific import button */}
                  <div className="form-group" style={{ marginTop: "20px" }}>
                    <button 
                      className="btn btn-primary" 
                      onClick={handleGmailImport} 
                      disabled={gmailImporting || selectedGmailAccounts.length === 0}
                      style={{ width: "100%", padding: "12px", fontSize: "16px" }}
                    >
                      {gmailImporting ? "⏳ Extracting Leads..." : "📧 Extract Leads from Emails"}
                    </button>
                    {selectedGmailAccounts.length === 0 && !gmailImporting && (
                      <small style={{ color: "#dc2626", display: "block", marginTop: "8px", textAlign: "center" }}>
                        ⚠️ Please select at least one email account above
                      </small>
                    )}
                  </div>
                </div>
              )}
            </div>

            <div className="modal-footer">
              <button className="btn btn-outline" onClick={() => resetImportModal()}>
                Cancel
              </button>
              {importMethod !== "gmail" && (
                <button className="btn btn-primary" onClick={handleImport} disabled={importing}>
                  {importing ? "⏳ Importing…" : "📥 Import Leads"}
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default AILeads;
