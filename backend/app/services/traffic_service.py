"""
Traffic Service
Handles traffic record creation, batch processing, and survey assignment
"""
from typing import List, Dict, Any, Optional
from datetime import datetime, timedelta, timezone
from pymongo import MongoClient
from bson import ObjectId


# Display status (list filter / stats cards) -> raw stored statuses.
_STATUS_FILTER = {
    "complete": ["complete", "COMPLETE"],
    "quota": ["quotafull", "QUOTAFULL", "QUOTA_FULL", "quota_full", "overquota", "OVERQUOTA"],
    "incomplete": ["incomplete", "INCOMPLETE", "CPX_TERMINATED_CINT_FALLBACK",
                   "CPX_FALLBACK", "fallback", "FALLBACK"],
    "terminate": ["terminated", "TERMINATED", "screenout", "SCREENOUT", "out", "OUT",
                  "quality_terminate", "QUALITY_TERM", "TERMINATE", "terminate", "NOT_ROUTED"],
}


def raw_statuses_for(display_status: Optional[str]) -> List[str]:
    """Normalized display status (Complete, Incomplete, Quota Full, Terminate) -> raw
    database statuses. Shared by the traffic list and the CSV export so both filter alike."""
    s = (display_status or "").lower()
    if not s:
        return []
    if "complete" in s and "incomplete" not in s:
        return _STATUS_FILTER["complete"]
    if "quota" in s:
        return _STATUS_FILTER["quota"]
    if "incomplete" in s:
        return _STATUS_FILTER["incomplete"]
    if "terminate" in s:
        return _STATUS_FILTER["terminate"]
    return []


def _panel_param(record: Dict[str, Any]) -> str:
    """The panelist ID from the entry link's `panel` parameter (older records)."""
    value = (record.get("params") or {}).get("panel") or ""
    if isinstance(value, list):
        value = value[0] if value else ""
    value = str(value).strip()
    return "" if value.upper() in {"{PANEL}", "[PANEL]", "[%PANEL%]", "%PANEL%", "{PANELIST}", "[PANELIST]"} else value[:50]


def traffic_filter_query(status: Optional[str] = None, search: Optional[str] = None,
                         survey_id: Optional[str] = None) -> Dict[str, Any]:
    """Mongo filter for the traffic list and its CSV export."""
    query: Dict[str, Any] = {}
    raw = raw_statuses_for(status)
    if raw:
        query["status"] = {"$in": raw}
    if survey_id:
        query["assignedSurveyId"] = survey_id
    if search:
        query["$or"] = [
            {"vendorId": {"$regex": search, "$options": "i"}},
            {"respondentId": {"$regex": search, "$options": "i"}},
            {"panelId": {"$regex": search, "$options": "i"}},
            {"countryCode": {"$regex": search, "$options": "i"}},
            {"assignedSurveyId": {"$regex": search, "$options": "i"}},
        ]
    return query


class TrafficService:
    """Service to manage traffic records and survey assignments"""
    
    def __init__(
        self,
        traffic_collection: Any,
        surveys_collection: Any,
        async_traffic_collection: Optional[Any] = None,
        async_surveys_collection: Optional[Any] = None
    ):
        """
        Initialize Traffic Service
        
        Args:
            traffic_collection: MongoDB collection for traffic records (Sync)
            surveys_collection: MongoDB collection for CPX surveys (Sync)
            async_traffic_collection: Motor collection for traffic records (Async)
            async_surveys_collection: Motor collection for CPX surveys (Async)
        """
        self.traffic_collection = traffic_collection
        self.surveys_collection = surveys_collection
        self.async_traffic_collection = async_traffic_collection
        self.async_surveys_collection = async_surveys_collection
        # project stats filter on params.pid; without this index every
        # project's stats scanned all ~716k traffic records (2 s each)
        try:
            if traffic_collection is not None:
                traffic_collection.create_index([("params.pid", 1), ("params.api", 1)], name="params_pid_api")
        except Exception as e:
            print(f"⚠️ Could not ensure traffic params_pid_api index: {e}")

    async def async_create_traffic_record(
        self,
        vendor_id: str,
        country_code: str,
        respondent_id: str,
        url: str = None,
        user_agent: str = None,
        params: Dict[str, Any] = None,
        client_ip: str = None,
        ip_source: str = None,
        device_fingerprint: str = None,
        fingerprint_source: str = None,
        fingerprint_components: Dict[str, Any] = None,
        email: str = None,
        profiling_data: Dict[str, Any] = None,
        source_origin: str = None,
        panel_id: str = None,
        extra_fields: Dict[str, Any] = None,
    ) -> str:
        """Create a new traffic record (Asynchronous)"""
        try:
            traffic_record = {
                "vendorId": vendor_id,
                "countryCode": country_code,
                "respondentId": respondent_id,
                "status": "INCOMPLETE",
                "createdAt": datetime.utcnow(),
                "updatedAt": datetime.utcnow(),
                "url": url,
                "userAgent": user_agent,
                "params": params or {},
                "clientIp": client_ip,
                "ipSource": ip_source,
                "deviceFingerprint": device_fingerprint,
                "fingerprintSource": fingerprint_source,
                "fingerprintComponents": fingerprint_components or {},
                "email": email,
                "profilingData": profiling_data or {},
                "sourceOrigin": source_origin,
                "panelId": panel_id or "",
                "assignedSurveyId": None,
                "redirectUrl": None,
                "outUrl": None,
            }
            if extra_fields:
                # Additive only (e.g. traffic_source / adTracking) — never overrides core fields
                for key, value in extra_fields.items():
                    traffic_record.setdefault(key, value)

            # Use async collection if available, fallback to sync in thread
            if self.async_traffic_collection is not None:
                result = await self.async_traffic_collection.insert_one(traffic_record)
            else:
                import asyncio
                result = await asyncio.to_thread(self.traffic_collection.insert_one, traffic_record)
                
            object_id = str(result.inserted_id)
            print(f"✅ Created traffic record (ASYNC): {object_id}")
            return object_id
            
        except Exception as e:
            print(f"❌ Error creating traffic record (ASYNC): {e}")
            raise
    
    def create_traffic_record(
        self,
        vendor_id: str,
        country_code: str,
        respondent_id: str,
        url: str = None,
        user_agent: str = None,
        params: Dict[str, Any] = None,
        client_ip: str = None,
        ip_source: str = None,
        device_fingerprint: str = None,
        fingerprint_source: str = None,
        fingerprint_components: Dict[str, Any] = None,
        email: str = None,
        profiling_data: Dict[str, Any] = None,
        source_origin: str = None,
        panel_id: str = None,
    ) -> str:
        """
        Create a new traffic record
        
        Args:
            vendor_id: Vendor ID (vid parameter)
            country_code: Country code (cc parameter)
            respondent_id: Respondent ID (rid parameter)
            url: Full URL that was accessed
            user_agent: Browser user agent
            params: All URL parameters
            client_ip: Client IP address for CPX targeting
            ip_source: Source of the IP (e.g., 'CF-Connecting-IP', 'X-Forwarded-For')
            device_fingerprint: Device fingerprint hash
            fingerprint_source: Source of the fingerprint (e.g., 'client', 'server')
            fingerprint_components: Components used to generate the fingerprint
            email: User's email address (mandatory)
            profiling_data: Optional user profiling payload (age/gender/etc)
            
        Returns:
            MongoDB ObjectId as string
        """
        try:
            traffic_record = {
                "vendorId": vendor_id,
                "countryCode": country_code,
                "respondentId": respondent_id,
                "status": "INCOMPLETE",
                "createdAt": datetime.utcnow(),
                "updatedAt": datetime.utcnow(),
                "url": url,
                "userAgent": user_agent,
                "params": params or {},
                "clientIp": client_ip,
                "ipSource": ip_source,
                "deviceFingerprint": device_fingerprint,
                "fingerprintSource": fingerprint_source,
                "fingerprintComponents": fingerprint_components or {},
                "email": email,
                "profilingData": profiling_data or {},
                "sourceOrigin": source_origin,
                "panelId": panel_id or "",
                "assignedSurveyId": None,
                "redirectUrl": None,
                "outUrl": None,
            }
            
            result = self.traffic_collection.insert_one(traffic_record)
            object_id = str(result.inserted_id)
            
            print(f"✅ Created traffic record: {object_id} (vid={vendor_id}, cc={country_code}, rid={respondent_id})")
            return object_id
            
        except Exception as e:
            print(f"❌ Error creating traffic record: {e}")
            raise
    
    def get_new_traffic_batch(self, batch_size: int = 100) -> List[Dict[str, Any]]:
        """
        Get a batch of NEW traffic records
        
        Args:
            batch_size: Number of records to fetch (default: 100)
            
        Returns:
            List of traffic record dictionaries
        """
        try:
            records = list(
                self.traffic_collection.find({"status": "INCOMPLETE"})
                .limit(batch_size)
            )
            
            # Convert ObjectId to string for JSON serialization
            for record in records:
                record["_id"] = str(record["_id"])
            
            print(f"📋 Retrieved {len(records)} NEW traffic records")
            return records
            
        except Exception as e:
            print(f"❌ Error fetching traffic batch: {e}")
            return []
    
    async def async_assign_survey_to_traffic(
        self,
        traffic_id: str,
        survey_id: str,
        redirect_url: str
    ) -> bool:
        """Assign a survey to a traffic record (Asynchronous)"""
        try:
            update_fields = {
                "status": "INCOMPLETE",
                "assignedSurveyId": survey_id,
                "redirectUrl": redirect_url,
                "assignedAt": datetime.utcnow(),
                "updatedAt": datetime.utcnow(),
            }
            
            if self.async_traffic_collection is not None:
                result = await self.async_traffic_collection.update_one(
                    {"_id": ObjectId(traffic_id)},
                    {"$set": update_fields}
                )
            else:
                import asyncio
                result = await asyncio.to_thread(
                    self.traffic_collection.update_one,
                    {"_id": ObjectId(traffic_id)},
                    {"$set": update_fields}
                )
            
            return result.modified_count > 0
                
        except Exception as e:
            print(f"❌ Error assigning survey (ASYNC): {e}")
            return False

    def assign_survey_to_traffic(
        self,
        traffic_id: str,
        survey_id: str,
        redirect_url: str
    ) -> bool:
        """
        Assign a survey to a traffic record and update status to INCOMPLETE
        
        Args:
            traffic_id: Traffic record ObjectId
            survey_id: Survey ID being assigned
            redirect_url: Generated redirect URL
            
        Returns:
            True if successful, False otherwise
        """
        try:
            result = self.traffic_collection.update_one(
                {"_id": ObjectId(traffic_id)},
                {
                    "$set": {
                        "status": "INCOMPLETE",
                        "assignedSurveyId": survey_id,
                        "redirectUrl": redirect_url,
                        "assignedAt": datetime.utcnow(),
                        "updatedAt": datetime.utcnow(),
                    }
                }
            )
            
            if result.modified_count > 0:
                print(f"✅ Assigned survey {survey_id} to traffic {traffic_id}")
                return True
            else:
                print(f"⚠️ Traffic record {traffic_id} not found or already assigned")
                return False
                
        except Exception as e:
            print(f"❌ Error assigning survey to traffic: {e}")
            return False
    
    def batch_assign_surveys(
        self,
        survey_id: str,
        survey_url: str,
        client_id: str,
        batch_size: int = 100
    ) -> Dict[str, Any]:
        """
        Assign a survey to a batch of NEW traffic records
        
        Args:
            survey_id: Survey ID to assign
            survey_url: Base survey URL
            client_id: Client ID for the survey
            batch_size: Number of records to process (default: 100)
            
        Returns:
            Dictionary with assignment statistics
        """
        try:
            # Get batch of NEW traffic records
            traffic_batch = self.get_new_traffic_batch(batch_size)
            
            if not traffic_batch:
                return {
                    "success": True,
                    "survey_id": survey_id,
                    "total_records": 0,
                    "assigned": 0,
                    "failed": 0,
                    "message": "No NEW traffic records available"
                }
            
            assigned_count = 0
            failed_count = 0
            redirect_urls = []
            
            for traffic in traffic_batch:
                try:
                    traffic_id = traffic["_id"]
                    country_code = traffic.get("countryCode", "")
                    respondent_id = traffic.get("respondentId", "")
                    
                    # Build redirect URL with traffic ObjectId embedded
                    # Format: https://survey.com/start?clientId=<clientId>-<trafficObjectId>&cc=<cc>&rid=<rid>
                    redirect_url = f"{survey_url}?clientId={client_id}-{traffic_id}&cc={country_code}&rid={respondent_id}"
                    
                    # Assign survey and update status
                    if self.assign_survey_to_traffic(traffic_id, survey_id, redirect_url):
                        assigned_count += 1
                        redirect_urls.append({
                            "traffic_id": traffic_id,
                            "redirect_url": redirect_url
                        })
                    else:
                        failed_count += 1
                        
                except Exception as e:
                    print(f"❌ Error processing traffic record {traffic.get('_id')}: {e}")
                    failed_count += 1
            
            result = {
                "success": True,
                "survey_id": survey_id,
                "total_records": len(traffic_batch),
                "assigned": assigned_count,
                "failed": failed_count,
                "redirect_urls": redirect_urls[:10],  # Return first 10 for verification
                "message": f"Assigned {assigned_count} traffic records to survey {survey_id}"
            }
            
            print(f"✅ Batch assignment complete: {assigned_count} assigned, {failed_count} failed")
            return result
            
        except Exception as e:
            print(f"❌ Error in batch assignment: {e}")
            return {
                "success": False,
                "survey_id": survey_id,
                "total_records": 0,
                "assigned": 0,
                "failed": 0,
                "error": str(e)
            }
    
    def batch_assign_surveys_with_entry_links(
        self,
        survey_id: str,
        cpx_service: Any,
        client_id: str,
        batch_size: int = 100,
        href: str = ""
    ) -> Dict[str, Any]:
        """
        Assign a survey to a batch of NEW traffic records with dynamically generated entry links.
        Each respondent gets a unique entry_link with their respondent_id as ext_user_id.
        
        Args:
            survey_id: Survey ID to assign
            cpx_service: CPX service instance for generating entry links
            client_id: Client ID for the survey
            batch_size: Number of records to process (default: 100)
            href: The CPX click-tracking URL (click.cpx-research.com) to use for entry links
            
        Returns:
            Dictionary with assignment statistics
        """
        try:
            # Get batch of NEW traffic records
            traffic_batch = self.get_new_traffic_batch(batch_size)
            
            if not traffic_batch:
                return {
                    "success": True,
                    "survey_id": survey_id,
                    "total_records": 0,
                    "assigned": 0,
                    "failed": 0,
                    "message": "No NEW traffic records available"
                }
            
            assigned_count = 0
            failed_count = 0
            redirect_urls = []
            
            for traffic in traffic_batch:
                try:
                    traffic_id = traffic["_id"]
                    country_code = traffic.get("countryCode", "")
                    respondent_id = traffic.get("respondentId", "")
                    
                    # Generate unique entry link using CPX click-tracking URL (click.cpx-research.com)
                    # Use traffic_id (SFWID) as subid_1 so we can look up the record on postback callback
                    entry_link = cpx_service.generate_entry_link(
                        survey_id=survey_id,
                        respondent_id=traffic_id,  # Use SFWID as subid_1 for callback tracking
                        href=href  # Pass CPX click-tracking URL
                    )
                    
                    if not entry_link:
                        print(f"⚠️ No href available for survey {survey_id}, skipping traffic {traffic_id}")
                        failed_count += 1
                        continue
                    
                    # Use CPX entry link verbatim (no additional params)
                    redirect_url = entry_link
                    
                    # Assign survey and update status
                    if self.assign_survey_to_traffic(traffic_id, survey_id, redirect_url):
                        assigned_count += 1
                        redirect_urls.append({
                            "traffic_id": traffic_id,
                            "respondent_id": respondent_id,
                            "redirect_url": redirect_url
                        })
                    else:
                        failed_count += 1
                        
                except Exception as e:
                    print(f"❌ Error processing traffic record {traffic.get('_id')}: {e}")
                    failed_count += 1
            
            result = {
                "success": True,
                "survey_id": survey_id,
                "total_records": len(traffic_batch),
                "assigned": assigned_count,
                "failed": failed_count,
                "redirect_urls": redirect_urls[:10],  # Return first 10 for verification
                "message": f"Assigned {assigned_count} traffic records to survey {survey_id} with unique entry links"
            }
            
            print(f"✅ Batch assignment with entry links complete: {assigned_count} assigned, {failed_count} failed")
            return result
            
        except Exception as e:
            print(f"❌ Error in batch assignment with entry links: {e}")
            return {
                "success": False,
                "survey_id": survey_id,
                "total_records": 0,
                "assigned": 0,
                "failed": 0,
                "error": str(e)
            }
    
    def update_traffic_status(
        self,
        traffic_id: str,
        status: str,
        redirect_url: str = None,
        out_url: str = None
    ) -> bool:
        """
        Update traffic record status
        
        Args:
            traffic_id: Traffic record ObjectId
            status: New status (complete, terminated, quotafull, etc.)
            redirect_url: Optional redirect URL to store (callback URL from survey)
            out_url: Optional out URL (vendor redirect URL where respondent is sent post-survey)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            update_data = {
                "status": status.upper(),
                "updatedAt": datetime.utcnow(),
            }
            
            if redirect_url:
                update_data["redirectUrl"] = redirect_url
            
            if out_url:
                update_data["outUrl"] = out_url
            
            if status.upper() == "COMPLETE":
                update_data["completedAt"] = datetime.utcnow()
            
            result = self.traffic_collection.update_one(
                {"_id": ObjectId(traffic_id)},
                {"$set": update_data}
            )
            
            if result.modified_count > 0:
                print(f"✅ Updated traffic {traffic_id} status to {status}")
                return True
            else:
                print(f"⚠️ Traffic record {traffic_id} not found")
                return False
                
        except Exception as e:
            print(f"❌ Error updating traffic status: {e}")
            return False
    
    def _normalize_status(self, status: str) -> str:
        """
        Normalize raw status values to display categories:
        - Complete
        - Incomplete
        - Quota Full
        - Terminate
        - Other (merged from other statuses)
        """
        if not status:
            return "Incomplete"
        
        status_lower = str(status).lower()
        
        # Map to display categories
        if "complete" in status_lower and "incomplete" not in status_lower:
            return "Complete"
        elif "quota" in status_lower or "quotafull" in status_lower or "overquota" in status_lower:
            return "Quota Full"
        elif status_lower == "not_routed":  # no study fits: sent to the vendor's terminate redirect
            return "Terminate"
        elif "terminate" in status_lower or "screenout" in status_lower or "term" in status_lower or status_lower == "out":
            return "Terminate"
        elif "incomplete" in status_lower:
            return "Incomplete"
        else:
            # For everything else, default to Incomplete
            return "Incomplete"

    def _is_complete_status(self, status: Any) -> bool:
        """Check whether a raw status value represents a complete."""
        status_lower = str(status or "").lower()
        return "complete" in status_lower and "incomplete" not in status_lower

    def _normalize_survey_source(self, source: Any) -> str:
        """Normalize survey source to CPX/CINT/UNKNOWN buckets."""
        source_upper = str(source or "").strip().upper()
        if source_upper == "CPX":
            return "CPX"
        if source_upper.startswith("CINT"):
            return "CINT"
        return "UNKNOWN"

    def _safe_parse_datetime(self, value: Any) -> Optional[datetime]:
        """Parse mixed datetime values safely (datetime, iso string, unix ts)."""
        if value is None:
            return None

        if isinstance(value, datetime):
            if value.tzinfo is not None:
                return value.astimezone(timezone.utc).replace(tzinfo=None)
            return value

        if isinstance(value, (int, float)):
            ts = float(value)
            # milliseconds epoch support
            if ts > 1e12:
                ts /= 1000.0
            try:
                return datetime.utcfromtimestamp(ts)
            except Exception:
                return None

        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return None

            candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            try:
                parsed = datetime.fromisoformat(candidate)
                if parsed.tzinfo is not None:
                    parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
                return parsed
            except Exception:
                pass

            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%m/%d/%Y, %I:%M:%S %p", "%m/%d/%Y %I:%M:%S %p"):
                try:
                    return datetime.strptime(raw, fmt)
                except Exception:
                    continue

        return None

    def get_dashboard_traffic_stats(
        self,
        days: int = 7,
        survey_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Build dashboard-friendly traffic stats using a single-pass MongoDB
        aggregation ($group by date).  No $facet, no $addToSet – constant
        memory usage so it won't OOM on a 2 GB VM.
        """
        try:
            window_days = max(1, min(int(days or 7), 30))
            now_utc = datetime.utcnow()
            start_day = (now_utc - timedelta(days=window_days - 1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )

            match_stage: Dict[str, Any] = {"createdAt": {"$gte": start_day}}
            if survey_id:
                match_stage["assignedSurveyId"] = survey_id

            # ----- status classification via $switch ----- #
            status_lower = {"$toLower": {"$ifNull": ["$status", ""]}}
            norm_status = {
                "$switch": {
                    "branches": [
                        {"case": {"$and": [
                            {"$ne": [{"$indexOfCP": [status_lower, "complete"]}, -1]},
                            {"$eq": [{"$indexOfCP": [status_lower, "incomplete"]}, -1]},
                        ]}, "then": "Complete"},
                        {"case": {"$or": [
                            {"$ne": [{"$indexOfCP": [status_lower, "quota"]}, -1]},
                            {"$ne": [{"$indexOfCP": [status_lower, "quotafull"]}, -1]},
                            {"$ne": [{"$indexOfCP": [status_lower, "overquota"]}, -1]},
                        ]}, "then": "Quota Full"},
                        {"case": {"$or": [
                            {"$ne": [{"$indexOfCP": [status_lower, "terminate"]}, -1]},
                            {"$ne": [{"$indexOfCP": [status_lower, "screenout"]}, -1]},
                            {"$ne": [{"$indexOfCP": [status_lower, "term"]}, -1]},
                            {"$eq": [status_lower, "out"]},
                        ]}, "then": "Terminate"},
                        {"case": {"$ne": [{"$indexOfCP": [status_lower, "incomplete"]}, -1]},
                         "then": "Incomplete"},
                    ],
                    "default": "Incomplete",
                },
            }

            # ----- source classification ----- #
            source_upper = {"$toUpper": {"$ifNull": ["$surveySource", ""]}}
            norm_source = {
                "$switch": {
                    "branches": [
                        {"case": {"$eq": [source_upper, "CPX"]}, "then": "CPX"},
                        {"case": {"$eq": [{"$substrCP": [{"$concat": [source_upper, "    "]}, 0, 4]}, "CINT"]},
                         "then": "CINT"},
                    ],
                    "default": "UNKNOWN",
                },
            }

            # ----- api flag ----- #
            api_raw = {"$ifNull": ["$params.api", ""]}
            is_api_true = {"$ne": [{"$toLower": {"$toString": api_raw}}, "false"]}

            # ----- date string (YYYY-MM-DD) for grouping ----- #
            date_str = {"$dateToString": {"format": "%Y-%m-%d", "date": "$createdAt"}}

            # ==================== PIPELINE ==================== #
            pipeline = [
                {"$match": match_stage},
                {"$addFields": {
                    "_ns": norm_status,
                    "_src": norm_source,
                    "_api": is_api_true,
                    "_day": date_str,
                    "_cc": {"$ifNull": [{"$toUpper": "$countryCode"}, "NA"]},
                }},
                # --- Stage 1: group by day --- #
                {"$group": {
                    "_id": "$_day",
                    "clicks": {"$sum": 1},
                    "complete": {"$sum": {"$cond": [{"$eq": ["$_ns", "Complete"]}, 1, 0]}},
                    "incomplete": {"$sum": {"$cond": [{"$eq": ["$_ns", "Incomplete"]}, 1, 0]}},
                    "terminate": {"$sum": {"$cond": [{"$eq": ["$_ns", "Terminate"]}, 1, 0]}},
                    "quota_full": {"$sum": {"$cond": [{"$eq": ["$_ns", "Quota Full"]}, 1, 0]}},
                    "cpx_entrants": {"$sum": {"$cond": [{"$eq": ["$_src", "CPX"]}, 1, 0]}},
                    "cpx_complete": {"$sum": {"$cond": [{"$and": [{"$eq": ["$_ns", "Complete"]}, {"$eq": ["$_src", "CPX"]}]}, 1, 0]}},
                    "cint_entrants": {"$sum": {"$cond": [{"$eq": ["$_src", "CINT"]}, 1, 0]}},
                    "cint_complete": {"$sum": {"$cond": [{"$and": [{"$eq": ["$_ns", "Complete"]}, {"$eq": ["$_src", "CINT"]}]}, 1, 0]}},
                    # API splits
                    "api_true": {"$sum": {"$cond": ["$_api", 1, 0]}},
                    "api_false": {"$sum": {"$cond": ["$_api", 0, 1]}},
                    "api_true_complete": {"$sum": {"$cond": [{"$and": ["$_api", {"$eq": ["$_ns", "Complete"]}]}, 1, 0]}},
                    "api_true_incomplete": {"$sum": {"$cond": [{"$and": ["$_api", {"$eq": ["$_ns", "Incomplete"]}]}, 1, 0]}},
                    "api_true_terminate": {"$sum": {"$cond": [{"$and": ["$_api", {"$eq": ["$_ns", "Terminate"]}]}, 1, 0]}},
                    "api_true_quota": {"$sum": {"$cond": [{"$and": ["$_api", {"$eq": ["$_ns", "Quota Full"]}]}, 1, 0]}},
                    "api_false_complete": {"$sum": {"$cond": [{"$and": [{"$not": "$_api"}, {"$eq": ["$_ns", "Complete"]}]}, 1, 0]}},
                    "api_false_incomplete": {"$sum": {"$cond": [{"$and": [{"$not": "$_api"}, {"$eq": ["$_ns", "Incomplete"]}]}, 1, 0]}},
                    "api_false_terminate": {"$sum": {"$cond": [{"$and": [{"$not": "$_api"}, {"$eq": ["$_ns", "Terminate"]}]}, 1, 0]}},
                    "api_false_quota": {"$sum": {"$cond": [{"$and": [{"$not": "$_api"}, {"$eq": ["$_ns", "Quota Full"]}]}, 1, 0]}},
                    # Source completes (including UNKNOWN)
                    "cpx_completes_total": {"$sum": {"$cond": [{"$and": [{"$eq": ["$_ns", "Complete"]}, {"$eq": ["$_src", "CPX"]}]}, 1, 0]}},
                    "cint_completes_total": {"$sum": {"$cond": [{"$and": [{"$eq": ["$_ns", "Complete"]}, {"$eq": ["$_src", "CINT"]}]}, 1, 0]}},
                    "unk_completes_total": {"$sum": {"$cond": [{"$and": [{"$eq": ["$_ns", "Complete"]}, {"$eq": ["$_src", "UNKNOWN"]}]}, 1, 0]}},
                    # unique users per day (approximate: count distinct respondentIds)
                    "unique_users_count": {"$sum": 1},
                }},
                {"$sort": {"_id": 1}},
            ]

            # Run the main aggregation
            day_results = list(self.traffic_collection.aggregate(pipeline, allowDiskUse=True))

            # ----- Separate aggregation for top countries (lightweight) ----- #
            country_pipeline = [
                {"$match": match_stage},
                {"$group": {
                    "_id": {"$ifNull": [{"$toUpper": "$countryCode"}, "NA"]},
                    "clicks": {"$sum": 1},
                }},
                {"$sort": {"clicks": -1}},
                {"$limit": 12},
            ]
            country_results = list(self.traffic_collection.aggregate(country_pipeline, allowDiskUse=True))

            # ----- Build day buckets ----- #
            day_keys: List[str] = []
            for offset in range(window_days):
                day = start_day + timedelta(days=offset)
                day_keys.append(day.strftime("%Y-%m-%d"))

            day_map = {r["_id"]: r for r in day_results}

            by_status = {"Complete": 0, "Incomplete": 0, "Quota Full": 0, "Terminate": 0}
            by_status_api_true = {"Complete": 0, "Incomplete": 0, "Quota Full": 0, "Terminate": 0}
            by_status_api_false = {"Complete": 0, "Incomplete": 0, "Quota Full": 0, "Terminate": 0}
            total = 0
            total_api_true = 0
            total_api_false = 0
            completes_by_source = {"CPX": 0, "CINT": 0, "UNKNOWN": 0}
            entrants_by_source = {"CPX": 0, "CINT": 0}
            active_users_total = 0

            daily = []
            for key in day_keys:
                r = day_map.get(key, {})
                clicks = r.get("clicks", 0)
                complete = r.get("complete", 0)
                incomplete = r.get("incomplete", 0)
                terminate = r.get("terminate", 0)
                quota_full = r.get("quota_full", 0)
                cpx_ent = r.get("cpx_entrants", 0)
                cpx_comp = r.get("cpx_complete", 0)
                cint_ent = r.get("cint_entrants", 0)
                cint_comp = r.get("cint_complete", 0)

                ir_cpx = round((cpx_comp / cpx_ent) * 100, 2) if cpx_ent > 0 else 0.0
                ir_cint = round((cint_comp / cint_ent) * 100, 2) if cint_ent > 0 else 0.0

                # unique users for this day (approximated as total clicks per day)
                day_user_count = r.get("unique_users_count", 0)

                daily.append({
                    "date": key,
                    "clicks": clicks,
                    "complete": complete,
                    "incomplete": incomplete,
                    "terminate": terminate,
                    "quota_full": quota_full,
                    "cpx_entrants": cpx_ent,
                    "cpx_complete": cpx_comp,
                    "cint_entrants": cint_ent,
                    "cint_complete": cint_comp,
                    "ir_cpx": ir_cpx,
                    "ir_cint": ir_cint,
                    "completes": complete,
                    "outs": max(0, clicks - complete),
                    "active_users": day_user_count,
                })

                # Accumulate totals
                total += clicks
                active_users_total += day_user_count
                by_status["Complete"] += complete
                by_status["Incomplete"] += incomplete
                by_status["Terminate"] += terminate
                by_status["Quota Full"] += quota_full

                total_api_true += r.get("api_true", 0)
                total_api_false += r.get("api_false", 0)
                by_status_api_true["Complete"] += r.get("api_true_complete", 0)
                by_status_api_true["Incomplete"] += r.get("api_true_incomplete", 0)
                by_status_api_true["Terminate"] += r.get("api_true_terminate", 0)
                by_status_api_true["Quota Full"] += r.get("api_true_quota", 0)
                by_status_api_false["Complete"] += r.get("api_false_complete", 0)
                by_status_api_false["Incomplete"] += r.get("api_false_incomplete", 0)
                by_status_api_false["Terminate"] += r.get("api_false_terminate", 0)
                by_status_api_false["Quota Full"] += r.get("api_false_quota", 0)

                entrants_by_source["CPX"] += cpx_ent
                entrants_by_source["CINT"] += cint_ent
                completes_by_source["CPX"] += r.get("cpx_completes_total", 0)
                completes_by_source["CINT"] += r.get("cint_completes_total", 0)
                completes_by_source["UNKNOWN"] += r.get("unk_completes_total", 0)

            top_countries = [
                {"code": r["_id"] or "NA", "clicks": r["clicks"]}
                for r in country_results
            ]

            ir_by_source = {
                "CPX": round((completes_by_source["CPX"] / entrants_by_source["CPX"]) * 100, 2)
                if entrants_by_source["CPX"] > 0 else 0.0,
                "CINT": round((completes_by_source["CINT"] / entrants_by_source["CINT"]) * 100, 2)
                if entrants_by_source["CINT"] > 0 else 0.0,
            }

            return {
                "total": total,
                "by_status": by_status,
                "by_status_api_true": by_status_api_true,
                "by_status_api_false": by_status_api_false,
                "total_api_true": total_api_true,
                "total_api_false": total_api_false,
                "daily": daily,
                "active_users_total": active_users_total,
                "completes_by_source": completes_by_source,
                "ir_by_source": ir_by_source,
                "country_clicks": top_countries,
                "generated_at": now_utc.isoformat(),
            }
        except Exception as e:
            print(f"❌ Error building dashboard traffic stats: {e}")
            import traceback
            traceback.print_exc()
            _empty_status = {"Complete": 0, "Incomplete": 0, "Quota Full": 0, "Terminate": 0}
            return {
                "total": 0,
                "by_status": dict(_empty_status),
                "by_status_api_true": dict(_empty_status),
                "by_status_api_false": dict(_empty_status),
                "total_api_true": 0,
                "total_api_false": 0,
                "daily": [],
                "active_users_total": 0,
                "completes_by_source": {"CPX": 0, "CINT": 0, "UNKNOWN": 0},
                "ir_by_source": {"CPX": 0.0, "CINT": 0.0},
                "country_clicks": [],
                "generated_at": datetime.utcnow().isoformat(),
            }

    def get_project_traffic_stats(self, pid: str) -> Dict[str, Any]:
        """
        Get traffic stats for a project by its survey number (PID).
        Filters: params.api = "false" AND params.pid = pid
        Returns completes, total_started, terminates, quota_full, median_loi, incidence_rate.
        """
        return self.get_projects_traffic_stats([pid]).get(str(pid)) or self._empty_project_stats()

    @staticmethod
    def _empty_project_stats() -> Dict[str, Any]:
        return {"total_started": 0, "completes": 0, "terminates": 0, "quota_full": 0,
                "median_loi": None, "incidence_rate": 0.0}

    def get_projects_traffic_stats(self, pids) -> Dict[str, Dict[str, Any]]:
        """The same stats for many projects in ONE read. The Projects page used
        to send one request per project (hundreds at once) as it opened."""
        import statistics as _stats
        wanted = [str(p) for p in pids if p not in (None, "")]
        acc = {p: {"total": 0, "completes": 0, "terminates": 0, "quota_full": 0, "loi": []} for p in wanted}
        try:
            projection = {"status": 1, "createdAt": 1, "completedAt": 1, "params.pid": 1}
            for record in self.traffic_collection.find(
                {"params.api": "false", "params.pid": {"$in": wanted}}, projection,
            ):
                a = acc.get(str((record.get("params") or {}).get("pid")))
                if a is None:
                    continue
                normalized = self._normalize_status(record.get("status", ""))
                a["total"] += 1
                if normalized == "Complete":
                    a["completes"] += 1
                    created = self._safe_parse_datetime(record.get("createdAt"))
                    completed_ = self._safe_parse_datetime(record.get("completedAt"))
                    if created and completed_:
                        secs = (completed_ - created).total_seconds()
                        if secs > 0:
                            a["loi"].append(secs / 60.0)
                elif normalized == "Terminate":
                    a["terminates"] += 1
                elif normalized == "Quota Full":
                    a["quota_full"] += 1
        except Exception as e:
            print(f"❌ Error getting project traffic stats for {len(wanted)} pids: {e}")
            return {p: self._empty_project_stats() for p in wanted}
        out = {}
        for p, a in acc.items():
            c, t = a["completes"], a["terminates"]
            out[p] = {
                "total_started": a["total"],
                "completes": c,
                "terminates": t,
                "quota_full": a["quota_full"],
                "median_loi": round(_stats.median(a["loi"]), 1) if a["loi"] else None,
                "incidence_rate": round(c / (c + t) * 100, 1) if (c + t) > 0 else 0.0,
            }
        return out

    def get_traffic_stats(self, survey_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Get traffic statistics by consolidated status (Complete, Incomplete, Quota Full)
        Optionally filtered by survey_id
        
        Args:
            survey_id: Optional survey ID to filter stats
            
        Returns:
            Dictionary with counts by consolidated status
        """
        try:
            # Build base filter
            base_filter = {}
            if survey_id:
                base_filter["assignedSurveyId"] = survey_id
            
            # Use targeted count_documents queries with the status index
            # instead of a full-collection $group aggregation
            complete_statuses = ["complete", "COMPLETE"]
            terminate_statuses = ["terminated", "TERMINATED", "screenout", "SCREENOUT", 
                                 "out", "OUT", "quality_terminate", "QUALITY_TERM", 
                                 "TERMINATE", "terminate"]
            quota_statuses = ["quotafull", "QUOTAFULL", "QUOTA_FULL", "quota_full",
                            "overquota", "OVERQUOTA"]
            incomplete_statuses = ["incomplete", "INCOMPLETE", 
                                  "CPX_TERMINATED_CINT_FALLBACK", "CPX_FALLBACK",
                                  "fallback", "FALLBACK", "CINT_WATERFALL_1"]
            
            # Run counts in 2 sequential pairs to avoid OOM on 2GB server
            from concurrent.futures import ThreadPoolExecutor
            
            def _count(statuses):
                return self.traffic_collection.count_documents(
                    {**base_filter, "status": {"$in": statuses}}, maxTimeMS=15000)
            
            # Pair 1: terminate (largest) + complete (smallest) 
            with ThreadPoolExecutor(max_workers=2) as executor:
                f_terminate = executor.submit(_count, terminate_statuses)
                f_complete = executor.submit(_count, complete_statuses)
                terminate_count = f_terminate.result()
                complete_count = f_complete.result()
            
            # Pair 2: incomplete + quota
            with ThreadPoolExecutor(max_workers=2) as executor:
                f_incomplete = executor.submit(_count, incomplete_statuses)
                f_quota = executor.submit(_count, quota_statuses)
                incomplete_count = f_incomplete.result()
                quota_count = f_quota.result()
            
            total = complete_count + terminate_count + quota_count + incomplete_count
            
            stats = {
                "total": total,
                "by_status": {
                    "Complete": complete_count,
                    "Terminate": terminate_count,
                    "Quota Full": quota_count,
                    "Incomplete": incomplete_count,
                }
            }
            
            return stats
            
        except Exception as e:
            print(f"❌ Error getting traffic stats: {e}")
            return {"total": 0, "by_status": {"Complete": 0, "Incomplete": 0, "Quota Full": 0, "Terminate": 0}}
    
    def get_all_surveys_traffic_stats(self) -> Dict[str, Dict[str, int]]:
        """
        Get aggregated traffic statistics (clicks and completes) for all surveys.
        
        Returns:
            Dictionary mapping survey_id -> {"clicks": int, "completes": int}
        """
        try:
            # Aggregate by survey_id and status
            pipeline = [
                {
                    "$match": {
                        "assignedSurveyId": {"$exists": True, "$ne": None}
                    }
                },
                {
                    "$group": {
                        "_id": {
                            "survey_id": "$assignedSurveyId",
                            "status": "$status"
                        },
                        "count": {"$sum": 1}
                    }
                }
            ]
            
            results = list(self.traffic_collection.aggregate(pipeline, maxTimeMS=10000))
            
            # Build stats dictionary
            stats_by_survey = {}
            for r in results:
                survey_id = r["_id"]["survey_id"]
                status = r["_id"]["status"]
                count = r["count"]
                
                if survey_id not in stats_by_survey:
                    stats_by_survey[survey_id] = {"clicks": 0, "completes": 0}
                
                # Count all records as clicks (any status means they clicked)
                stats_by_survey[survey_id]["clicks"] += count
                
                # Only count COMPLETE status as completes
                if status == "COMPLETE":
                    stats_by_survey[survey_id]["completes"] += count
            
            return stats_by_survey
            
        except Exception as e:
            print(f"❌ Error getting all surveys traffic stats: {e}")
            return {}
    
    def list_traffic_records(
        self,
        page: int = 1,
        page_size: int = 20,
        status: Optional[str] = None,
        search: Optional[str] = None,
        survey_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        List traffic records with pagination and optional filters
        
        Args:
            page: Page number (1-indexed)
            page_size: Records per page
            status: Filter by normalized status (Complete, Incomplete, Quota Full)
            search: Search in vendorId, respondentId, or countryCode
            survey_id: Filter by assigned survey ID
            
        Returns:
            Dictionary with records and pagination info
        """
        def _serialize_datetime(value):
            """Safely serialize datetime or string to ISO format"""
            if value is None:
                return None
            if isinstance(value, datetime):
                return value.isoformat()
            if isinstance(value, str):
                return value  # Already a string, return as-is
            return str(value)
        
        try:
            # Build query (shared with the CSV export)
            query = traffic_filter_query(status, search, survey_id)
            
            # Use separate count + find instead of $facet aggregation for better performance
            # $facet does a full collection scan; find().sort().skip().limit() uses _id index
            MAX_TIME_MS = 30000
            skip = (page - 1) * page_size

            # Get total count - use fast estimated_document_count when no filters
            if not query:
                total_count = self.traffic_collection.estimated_document_count()
            else:
                total_count = self.traffic_collection.count_documents(query, maxTimeMS=MAX_TIME_MS)
            
            # Get records using find (sort by _id desc uses the default _id index)
            records = list(
                self.traffic_collection.find(query)
                .sort("_id", -1)
                .skip(skip)
                .limit(page_size)
                .max_time_ms(MAX_TIME_MS)
            )

            total_pages = (total_count + page_size - 1) // page_size if total_count > 0 else 0
            
            # Serialize for JSON response - handle both old and new schema
            serialized_records = []
            for record in records:
                # Get createdAt, falling back to timestamp for old records
                created_at = record.get("createdAt") or record.get("timestamp")
                raw_status = record.get("status", "")
                
                serialized = {
                    "_id": str(record.get("_id", "")),
                    "vendorId": record.get("vendorId", ""),
                    "countryCode": record.get("countryCode", ""),
                    "respondentId": record.get("respondentId", ""),
                    # SurveyFieldwork Panel member (SFW…); the rid on panel links is random
                    "panelId": record.get("panelId") or _panel_param(record),
                    "status": self._normalize_status(raw_status),
                    "assignedSurveyId": record.get("assignedSurveyId"),
                    "redirectUrl": record.get("redirectUrl"),
                    "outUrl": record.get("outUrl"),
                    "cpxCallbackUrl": record.get("cpxCallbackUrl"),
                    # Cint-specific fields
                    "surveySource": record.get("surveySource"),
                    "currentCintLink": record.get("currentCintLink"),
                    "currentCintSurveyId": record.get("currentCintSurveyId"),
                    "cintCallbackUrl": record.get("cintCallbackUrl"),
                    "cint_hashed_pid": record.get("cint_hashed_pid"),
                    "cint_mid": record.get("cint_mid"),
                    "cint_revenue": record.get("cint_revenue"),
                    "cint_profiling_params": record.get("cint_profiling_params", {}),
                    "profilingData": record.get("profilingData", {}),
                    # Timestamps
                    "createdAt": _serialize_datetime(created_at),
                    "updatedAt": _serialize_datetime(record.get("updatedAt")),
                    "assignedAt": _serialize_datetime(record.get("assignedAt")),
                    "completedAt": _serialize_datetime(record.get("completedAt")),
                    "params": record.get("params", {}),
                }
                serialized_records.append(serialized)
            
            return {
                "records": serialized_records,
                "pagination": {
                    "page": page,
                    "page_size": page_size,
                    "total": total_count,
                    "total_pages": total_pages,
                }
            }
            
        except Exception as e:
            print(f"❌ Error listing traffic records: {e}")
            return {
                "records": [],
                "pagination": {"page": page, "page_size": page_size, "total": 0, "total_pages": 0}
            }
