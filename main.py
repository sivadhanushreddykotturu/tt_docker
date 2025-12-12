from fastapi import FastAPI, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from bs4 import BeautifulSoup
import requests
from io import BytesIO
import logging
import os
import secrets
from datetime import datetime, timedelta
# Import for extracting parameters from the 'crudjax' link and decoding the URL
from urllib.parse import urlparse, parse_qs, unquote 


# ------------------ LOGGING ------------------
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="TimeTable & Attendance Backend", version="4.0.0 (Register Integrated)")

@app.on_event("startup")
async def startup_event():
    logger.info("✅ FastAPI app starting...")
    logger.info(f"Environment: PORT={os.getenv('PORT', '8080')}")

# ------------------ CORS ------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Session-ID"], # Expose the custom header
)

# ------------------ HEALTH ------------------
@app.get("/")
def health():
    return {"message": "Backend running ✅", "status": "healthy"}

# ------------------ CAPTCHA STORE ------------------
captcha_sessions = {}

def cleanup_expired_sessions():
    try:
        current_time = datetime.now()
        expired_sessions = []
        for session_id, data in captcha_sessions.items():
            # Keep sessions active for 10 minutes
            if current_time - data["created_at"] > timedelta(minutes=10):
                expired_sessions.append(session_id)

        for session_id in expired_sessions:
            del captcha_sessions[session_id]

        if expired_sessions:
            logger.info(f"Cleaned up {len(expired_sessions)} expired sessions")
    except Exception as e:
        logger.error(f"Error cleaning up sessions: {e}")

# ------------------ CAPTCHA ROUTE ------------------
@app.get("/get-captcha")
def get_captcha():
    cleanup_expired_sessions()
    try:
        session = requests.Session()
        base_url = "https://newerp.kluniversity.in"
        login_url = f"{base_url}/index.php?r=site%2Flogin"
        headers = {"User-Agent": "Mozilla/5.0"}

        logger.info("Fetching login page and CSRF token...")
        res = session.get(login_url, headers=headers, timeout=30)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")
        csrf_meta = soup.find("meta", {"name": "csrf-token"})
        if not csrf_meta:
            raise HTTPException(status_code=500, detail="Failed to get CSRF token")
        csrf = csrf_meta["content"]

        logger.info("Triggering CAPTCHA with a dummy request...")
        dummy_data = {"_csrf": csrf, "LoginForm[username]": "", "LoginForm[password]": ""}
        res_post = session.post(login_url, data=dummy_data, headers=headers, timeout=30)
        res_post.raise_for_status()
        soup_post = BeautifulSoup(res_post.text, "html.parser")

        captcha_img_tag = soup_post.find("img", src=lambda x: x and "r=site%2Fcaptcha" in x)
        if not captcha_img_tag:
             # Fallback check if CAPTCHA is available on the initial page
            captcha_img_tag = soup.find("img", src=lambda x: x and "r=site%2Fcaptcha" in x)
            if not captcha_img_tag:
                 raise HTTPException(status_code=500, detail="CAPTCHA image not found.")

        captcha_url = base_url + captcha_img_tag["src"].replace("&amp;", "&")
        logger.info(f"Fetching CAPTCHA from: {captcha_url}")
        captcha_response = session.get(captcha_url, timeout=30)
        captcha_response.raise_for_status()

        session_id = secrets.token_urlsafe(16)
        captcha_sessions[session_id] = {
            "session": session,
            "csrf": csrf,
            "created_at": datetime.now()
        }
        logger.info(f"Session created with ID: {session_id[:8]}...")

        response = StreamingResponse(BytesIO(captcha_response.content), media_type="image/jpeg")
        response.headers["X-Session-ID"] = session_id
        return response

    except requests.exceptions.RequestException as e:
        logger.error(f"Network error in get_captcha: {e}")
        raise HTTPException(status_code=500, detail="Network error while fetching CAPTCHA")
    except Exception as e:
        logger.error(f"Unexpected error in get_captcha: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")

# ------------------ FETCH TIMETABLE ------------------
@app.post("/fetch-timetable")
def fetch_timetable(
    username: str = Form(...),
    password: str = Form(...),
    captcha: str = Form(...),
    session_id: str = Form(...),
    academic_year_code: str = Form(default="19"),
    semester_id: str = Form(default="1")
):
    if session_id not in captcha_sessions:
        raise HTTPException(status_code=400, detail="Invalid or expired session.")
    session_data = captcha_sessions[session_id]
    session = session_data["session"]
    csrf = session_data["csrf"]
    base_url = "https://newerp.kluniversity.in"
    login_url = f"{base_url}/index.php?r=site%2Flogin"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        login_payload = {
            "_csrf": csrf,
            "LoginForm[username]": username,
            "LoginForm[password]": password,
            "LoginForm[captcha]": captcha,
        }
        login_response = session.post(login_url, data=login_payload, headers=headers, timeout=30)
        login_response.raise_for_status()
        if "Logout" not in login_response.text:
            raise HTTPException(status_code=400, detail="Invalid credentials or captcha")
        logger.info(f"fetching timetable for user: {username} ")
        tt_url = f"{base_url}/index.php?r=timetables%2Funiversitymasteracademictimetableview%2Findividualstudenttimetableget&UniversityMasterAcademicTimetableView%5Bacademicyear%5D={academic_year_code}&UniversityMasterAcademicTimetableView%5Bsemesterid%5D={semester_id}"
        tt_response = session.get(tt_url, headers=headers, timeout=30)
        tt_response.raise_for_status()
        soup_tt = BeautifulSoup(tt_response.text, "html.parser")
        table = soup_tt.find("table")
        if not table:
            raise HTTPException(status_code=404, detail="Timetable not found")
        thead = table.find("thead")
        headers = [th.text.strip() for th in thead.find_all("th")][1:]
        tbody = table.find("tbody")
        timetable = {}
        for row in tbody.find_all("tr"):
            cols = row.find_all("td")
            day = cols[0].text.strip()
            slots = [td.text.strip() for td in cols[1:]]
            timetable[day] = dict(zip(headers, slots))
        return {"success": True, "timetable": timetable}
    except requests.exceptions.RequestException as e:
        logger.error(f"Network error in fetch_timetable: {e}")
        raise HTTPException(status_code=500, detail="Network error while fetching timetable")
    except Exception as e:
        logger.error(f"Unexpected error in fetch_timetable: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")
    finally:
        if session_id in captcha_sessions:
            del captcha_sessions[session_id]

# ------------------ FETCH ATTENDANCE (INTEGRATED REGISTER LOGIC) ------------------
@app.post("/fetch-attendance")
def fetch_attendance(
    username: str = Form(...),
    password: str = Form(...),
    captcha: str = Form(...),
    session_id: str = Form(...),
    academic_year_code: str = Form(...),
    semester_id: str = Form(...)
):
    if session_id not in captcha_sessions:
        raise HTTPException(status_code=400, detail="Invalid or expired session. Please refresh and try again.")
    session_data = captcha_sessions[session_id]
    session = session_data["session"]
    csrf = session_data["csrf"]
    base_url = "https://newerp.kluniversity.in"
    login_url = f"{base_url}/index.php?r=site%2Flogin"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        login_payload = {
            "_csrf": csrf,
            "LoginForm[username]": username,
            "LoginForm[password]": password,
            "LoginForm[captcha]": captcha,
        }
        login_response = session.post(login_url, data=login_payload, headers=headers, timeout=30)
        login_response.raise_for_status()
        if "Logout" not in login_response.text:
            raise HTTPException(status_code=400, detail="Invalid credentials or captcha")
        logger.info(f"Login successful for user: {username} ")
        attendance_url = f"{base_url}/index.php?r=studentattendance%2Fstudentdailyattendance%2Fcourselist"
        post_login_soup = BeautifulSoup(login_response.text, "html.parser")
        post_login_csrf_meta = post_login_soup.find("meta", {"name": "csrf-token"})
        if not post_login_csrf_meta:
            raise HTTPException(status_code=500, detail="Could not find CSRF token on post-login page.")
        post_login_csrf = post_login_csrf_meta["content"]
        
        # --- Prepare Headers for the POST request to fetch attendance list ---
        attendance_payload = {
            "_csrf": post_login_csrf,
            "DynamicModel[academicyear]": academic_year_code,
            "DynamicModel[semesterid]": semester_id,
        }
        attendance_response = session.post(attendance_url, data=attendance_payload, headers=headers, timeout=30)
        attendance_response.raise_for_status()
        
        attendance_soup = BeautifulSoup(attendance_response.text, "html.parser")
        container = attendance_soup.find("div", id="w0")
        if not container:
            raise HTTPException(status_code=404, detail="Could not find the attendance data container on the page.")
        table = container.find("table", class_="table table-striped table-bordered")
        if not table:
            raise HTTPException(status_code=404, detail="Could not find the attendance table within the container.")
        table_headers = [th.text.strip() for th in table.find("thead").find_all("th")]
        attendance_data = []
        for row in table.find("tbody").find_all("tr"):
            cells = row.find_all("td")
            if not cells:
                continue
            
            # Store all text data except the last cell (the 'Register' link)
            row_data = {table_headers[i]: cells[i].text.strip() for i in range(len(table_headers) - 1)}
            
            # --- START NEW REGISTER INTEGRATION LOGIC ---
            register_link = cells[-1].find("a", class_="crudjax")
            register_details = {"message": "Register link not available"}
            
            if register_link and 'href' in register_link.attrs:
                # Extract the encrypted parameters from the crudjax link
                href = register_link['href']
                
                # The raw URL from the HTML is the most reliable source, as Python's parsing
                # logic is what corrupted the encrypted keys. We use split and re-assembly
                # to reconstruct the register URL using the exact encoded string from the href.
                try:
                    
                    # Let's rebuild the URL by carefully handling the raw components from the original href:
                    # The href looks like: /index.php?r=studentattendance%2F...&id=ENCRYPTED&profileid=ENCRYPTED
                    
                    # We only want the part starting after the base path, which is the exact query string.
                    # We must unquote the base path's r=... part once to prevent double encoding (%252F).
                    
                    # 1. Get the path after the base URL (e.g., /index.php?r=...)
                    full_relative_path = href.split(base_url)[-1] 

                    # 2. Extract the part that starts after /index.php?r=
                    # This segment contains the raw, correctly encoded parameters.
                    register_url_segment = full_relative_path.split('?r=')[-1]
                    
                    # We must UNQUOTE the `r` value to prevent double-encoding of slashes (`%2F` becoming `%252F`), 
                    # but only UNQUOTE the *path* part, leaving the *parameters* alone.
                    
                    # Find the first '&' which separates the path from the parameters
                    r_param_end = register_url_segment.find('&')
                    if r_param_end != -1:
                        # Path (r=...) is everything up to the first &
                        r_path = register_url_segment[:r_param_end]
                        r_path_unquoted = unquote(r_path)
                        # Params are everything from the first & onwards
                        params_raw = register_url_segment[r_param_end:] 
                        
                        # Rebuild URL: base path + unquoted path segment + raw parameters
                        register_url = (
                            f"{base_url}/index.php?r={r_path_unquoted}{params_raw}"
                        )
                    else:
                        # Should not happen, but a fallback if only the 'r' parameter exists
                        register_url = f"{base_url}/index.php?r={unquote(register_url_segment)}"

                    logger.info(f"Fetching embedded register using reconstructed URL...")
                    
                    # Add CSRF token as a URL parameter
                    register_url_with_csrf = f"{register_url}&_csrf={post_login_csrf}"
                    
                    # Make nested GET request using the active session.
                    register_response = session.get(register_url_with_csrf, headers=headers, timeout=30, verify=False) 
                    register_response.raise_for_status()
                    register_soup = BeautifulSoup(register_response.text, "html.parser")
                    
                    # Use a specific finder for the register table.
                    table_container = register_soup.find("div", class_="card-body") 
                    if not table_container:
                        table_container = register_soup.find("div", id="w0") 
                    
                    table_register = None
                    if table_container:
                        table_register = table_container.find("table", class_="table table-striped table-bordered")
                    
                    if table_register:
                        # Scrape register headers and determine metadata vs. daily slots
                        all_headers = [th.text.strip() for th in table_register.find("thead").find_all("th") if th.text.strip()]
                        metadata_count = 14 
                        
                        metadata_headers = all_headers[:metadata_count]
                        daily_attendance_headers = all_headers[metadata_count:]
                        
                        register_rows = table_register.find("tbody").find_all("tr")
                        if register_rows:
                            cells_detail = register_rows[0].find_all("td")
                            # Ensure we have enough cells to parse the metadata
                            if len(cells_detail) >= metadata_count:
                                
                                # Extract static metadata (Percentage, Total Conducted, etc.)
                                register_metadata = {header: cells_detail[i].text.strip() for i, header in enumerate(metadata_headers) if i < len(cells_detail)}
                                
                                # Extract daily P/A attendance
                                daily_attendance = []
                                for i, header in enumerate(daily_attendance_headers):
                                    cell_index = metadata_count + i
                                    if cell_index < len(cells_detail):
                                        daily_attendance.append({
                                            "date_slot": header,
                                            "status": cells_detail[cell_index].text.strip()
                                        })
                                
                                register_details = {
                                    "metadata": register_metadata,
                                    "daily_attendance": daily_attendance
                                }
                            else:
                                register_details = {"message": f"Incomplete cell data found. Expected at least {metadata_count} cells, got {len(cells_detail)}."}
                        else:
                            register_details = {"message": "No detailed register rows found in tbody."}
                    else:
                        register_details = {"message": "No register table found on detail page using combined selectors."}

                except requests.exceptions.RequestException as e:
                    logger.error(f"Nested network error fetching register for {href[:20]}...: {e}")
                    register_details = {"message": "Error fetching register details due to network/authorization issue. (Check URL encoding)"}
                except Exception as e:
                    logger.error(f"Nested scraping error fetching register for {href[:20]}...: {e}", exc_info=True)
                    register_details = {"message": "Error parsing register details."}

            # Add the detailed register data to the main course row
            row_data['register_details'] = register_details
            # --- END NEW REGISTER INTEGRATION LOGIC ---
            
            attendance_data.append(row_data)

        if not attendance_data:
            return {"success": True, "message": "No attendance data found for the selected period.", "attendance": []}
        return {"success": True, "attendance": attendance_data}
    except requests.exceptions.RequestException as e:
        logger.error(f"Network error during attendance fetch: {e}")
        raise HTTPException(status_code=500, detail="A network error occurred.")
    except HTTPException as e:
        raise e
    except Exception as e:
        logger.error(f"An unexpected error occurred: {e}", exc_info=True)
        # Handle the `fetch-timetable` route, as the original error points to it:
        if "timetable" in locals() and timetable is None:
             raise HTTPException(status_code=500, detail="An internal server error occurred during initial data fetching.")
        raise HTTPException(status_code=500, detail="An internal server error occurred.")
    finally:
        if session_id in captcha_sessions:
            del captcha_sessions[session_id]
            logger.info(f"Session {session_id[:8]}... cleaned up.")



import httpx
import time

OWNER = "sivadhanushreddykotturu"
REPO = "TimeTablekl"

_cached_commit = None
_last_fetch_time = 0
CACHE_TTL = 300  # cache 1 hour
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")

@app.get("/latest-commit")
async def latest_commit():
    global _cached_commit, _last_fetch_time

    # ✅ Serve from cache if still fresh
    if _cached_commit and (time.time() - _last_fetch_time < CACHE_TTL):
        return {**_cached_commit, "cached": True}

    url = f"https://api.github.com/repos/{OWNER}/{REPO}/commits"
    headers = {"Accept": "application/vnd.github+json"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        commit = data[0]
        latest = {
            "author": commit["commit"]["author"]["name"],
            "message": commit["commit"]["message"],
            "avatar": commit["author"]["avatar_url"] if commit.get("author") else None,
            "url": commit["html_url"],
            "date": commit["commit"]["author"]["date"],
        }

        _cached_commit = latest
        _last_fetch_time = time.time()
        return {**latest, "cached": False}

    except httpx.HTTPStatusError as e:
        # handle rate limit or auth errors nicely
        if e.response.status_code == 403:
            raise HTTPException(status_code=429, detail="GitHub API rate limit reached or token missing.")
        raise HTTPException(status_code=500, detail="Failed to fetch commit data from GitHub.")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Unexpected error: {e}")


   
        raise HTTPException(status_code=500, detail="Failed to fetch latest commit")


@app.post("/fetch-seating-plan")
def fetch_seating_plan(
    username: str = Form(...),
    password: str = Form(...),
    captcha: str = Form(...),
    session_id: str = Form(...),
):
    """
    Fetches the student seating plan details from the KLU ERP portal.
    (Updated to reflect the correct field mappings: course_code -> admission_number, 
    room_block -> course_code, and entry_allotment_time -> room_no)
    """
    if session_id not in captcha_sessions:
        raise HTTPException(status_code=400, detail="Invalid or expired session. Please refresh and try again.")
    
    session_data = captcha_sessions[session_id]
    session = session_data["session"]
    csrf = session_data["csrf"]
    base_url = "https://newerp.kluniversity.in"
    login_url = f"{base_url}/index.php?r=site%2Flogin"
    headers = {"User-Agent": "Mozilla/5.0"}
    
    try:
        # --- Login Logic (Reuse) ---
        login_payload = {
            "_csrf": csrf,
            "LoginForm[username]": username,
            "LoginForm[password]": password,
            "LoginForm[captcha]": captcha,
        }
        login_response = session.post(login_url, data=login_payload, headers=headers, timeout=30)
        login_response.raise_for_status()
        
        if "Logout" not in login_response.text:
            raise HTTPException(status_code=400, detail="Invalid credentials or captcha")

        # --- Fetch Seating Plan Page ---
        seating_plan_url = f"{base_url}/index.php?r=examsection%2Fexam-invigilator-student-room-allotment-info%2Fstud_my_seating_plan"
        seating_plan_response = session.get(seating_plan_url, headers=headers, timeout=30)
        seating_plan_response.raise_for_status()
        
        soup_sp = BeautifulSoup(seating_plan_response.text, "html.parser")
        
        # --- Data Extraction Logic ---
        container = soup_sp.find("div", id="exam-invigilator-student-room-allotment-info-pjax")
        if not container:
             raise HTTPException(status_code=404, detail="Could not find the seating plan container on the page.")

        table = container.find("table")
        if not table:
            raise HTTPException(status_code=404, detail="Could not find the seating plan table.")

        tbody = table.find("tbody")
        seating_plan_data = []
        
        for row in tbody.find_all("tr"):
            cells = row.find_all("td")
            
            if not cells or len(cells) < 8:
                logger.debug(f"Skipping row with insufficient cells. Found {len(cells)} cells.")
                continue

            row_data = {
                "date": cells[2].text.strip(),
                "exam_type": cells[3].text.strip(),
                "time_slot": cells[4].text.strip(),
                "admission_number": cells[5].text.strip(), 
                "course_code": cells[6].text.strip(),     
                "room_no": cells[7].text.strip()          
            }

            seating_plan_data.append(row_data)

        if not seating_plan_data:
            raise HTTPException(status_code=404, detail="No seating plan details found in the table body.")
            
        return {"success": True, "seating_plan": seating_plan_data}

    except Exception as e:
        logger.error(f"Error fetching seating plan: {e}")
        # Re-raise HTTPException for controlled error messages
        if isinstance(e, HTTPException):
            raise e
        raise HTTPException(status_code=500, detail=f"An unexpected error occurred: {e}")
        
    finally:
        # --- Cleanup Logic (Reuse) ---
        if session_id in captcha_sessions:
            del captcha_sessions[session_id]
