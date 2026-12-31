const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "";
const ACCESS_TOKEN_STORAGE_KEY = "cmnc_access_token";
const AUTHENTICATION_REQUIRED_EVENT = "cmnc:authentication-required";

export type Classroom = {
    id: number;
    router_id: number;
    name: string;
    subnet_cidr: string;
    vlan_id: number | null;
    display_order: number;
    is_active: boolean;
    is_service: boolean;
};

export type DashboardDevice = {
    id: number;
    classroom_id: number;
    mac_address: string;
    inventory_name: string;
    hostname: string | null;
    static_ip: string | null;
    active_ip: string | null;
    observed_hostname: string | null;
    row_index: number | null;
    column_index: number | null;
    is_pinned: boolean;
    wan_allowed: boolean;
    wan_protected: boolean;
    veyon_bulk_protected: boolean;
    wol_protected: boolean;
    is_non_pc?: boolean;
    hidden_from_overview?: boolean;
    policy_generation: number;
    sync_status: string;
    sync_error: string | null;
    online: boolean;
    last_seen_at: string | null;
    wan_state_since?: string | null;
    online_state_since?: string | null;
    current_user_known?: boolean;
    current_user?: string | null;
    screen_mode?: "screen-lock" | "demo-fullscreen" | "demo-window" | null;
};

export type DynamicDevice = {
    id: number;
    router_id: number;
    mac_address: string;
    active_ip: string | null;
    hostname: string | null;
    dynamic: boolean | null;
    active: boolean;
    last_seen_at: string | null;
    raw: Record<string, unknown>;
};

export type CameraQuality = "main" | "sub" | `mid_${string}`;

export type ClassroomCamera = {
    id: number | null;
    name: string;
    enabled: boolean;
    qualities: CameraQuality[];
    quality_resolutions?: Partial<Record<CameraQuality, string>>;
    onvif?: boolean;
    default_quality: CameraQuality;
};

export type CameraSessionResponse = {
    session_id: string;
    expires_in_seconds: number;
};

export type ClassroomDashboard = {
    veyon_configured: boolean;
    veyon_configuration_stale: boolean;
    classroom: Classroom;
    devices: DashboardDevice[];
    dynamic_devices: DynamicDevice[];
    cameras: ClassroomCamera[];
};

export type CurrentPrincipal = {
    user_id?: number | string;
    id?: number | string;
    username?: string;
    login?: string;
    display_name?: string | null;
    principal_type?: string;
    role?: string;
    permissions: string[];
    classroom_ids?: number[];
    allowed_classroom_ids?: number[];
};

export type LoginResponse = {
    access_token: string;
    token_type: string;
};

export type BuildInfo = {
    git_commit?: string;
    git_commit_count: number;
    compose_build_number: number;
    version: string;
    built_at: string | null;
};

export function getAccessToken(): string | null {
    return window.localStorage.getItem(ACCESS_TOKEN_STORAGE_KEY);
}

export function setAccessToken(token: string): void {
    window.localStorage.setItem(ACCESS_TOKEN_STORAGE_KEY, token);
}

export function extractErrorDetail(error: unknown): string {
    const fallback = "Unknown error";

    if (error instanceof Error) {
        return extractErrorDetail(error.message);
    }

    if (typeof error === "object" && error !== null) {
        if ("detail" in error) {
            return stringifyErrorDetail((error as { detail: unknown }).detail) || fallback;
        }

        if ("message" in error) {
            return extractErrorDetail((error as { message: unknown }).message);
        }
    }

    if (typeof error !== "string") {
        return fallback;
    }

    const text = error.trim();

    if (text === "") {
        return fallback;
    }

    try {
        const parsed = JSON.parse(text) as unknown;

        if (typeof parsed === "object" && parsed !== null) {
            if ("detail" in parsed) {
                return stringifyErrorDetail((parsed as { detail: unknown }).detail) || text;
            }

            if ("message" in parsed) {
                return extractErrorDetail((parsed as { message: unknown }).message);
            }
        }
    } catch {
        // Это обычная строка, не JSON.
    }

    return text;
}

function stringifyErrorDetail(detail: unknown): string {
    if (typeof detail === "string") {
        return detail;
    }

    if (Array.isArray(detail)) {
        return detail
            .map((item) => {
                if (typeof item === "object" && item !== null && "msg" in item) {
                    return String((item as { msg: unknown }).msg);
                }

                return extractErrorDetail(item);
            })
            .filter((item) => item.trim() !== "")
            .join("; ");
    }

    if (detail === null || detail === undefined) {
        return "";
    }

    return String(detail);
}

export function clearAccessToken(): void {
    window.localStorage.removeItem(ACCESS_TOKEN_STORAGE_KEY);
    window.localStorage.removeItem("access_token");
    window.localStorage.removeItem("token");
}

export function onAuthenticationRequired(listener: () => void): () => void {
    window.addEventListener(AUTHENTICATION_REQUIRED_EVENT, listener);
    return () => window.removeEventListener(AUTHENTICATION_REQUIRED_EVENT, listener);
}

export async function fetchAuthenticated(path: string, init?: RequestInit): Promise<Response> {
    const token = getAccessToken();
    const headers = new Headers(init?.headers);
    const useSavedToken = !headers.has("Authorization");
    if (token && useSavedToken) {
        headers.set("Authorization", `Bearer ${token}`);
    }

    const response = await fetch(`${API_BASE_URL}${path}`, { ...init, headers });
    if (response.status === 401 && useSavedToken && token && token === getAccessToken()) {
        clearAccessToken();
        window.dispatchEvent(new Event(AUTHENTICATION_REQUIRED_EVENT));
    }
    return response;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
    const headers = new Headers(init?.headers);
    if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await fetchAuthenticated(path, { ...init, headers });

    if (!response.ok) {
        const message = await readErrorMessage(response);
        throw new Error(message || `HTTP ${response.status}`);
    }

    if (response.status === 204) {
        return undefined as T;
    }

    const data: unknown = await response.json();
    return data as T;
}

async function readErrorMessage(response: Response): Promise<string> {
    const text = await response.text();
    return extractErrorDetail(text);
}

async function postLoginJson(username: string, password: string): Promise<Response> {
    return fetch(`${API_BASE_URL}/api/auth/login`, {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
        },
        body: JSON.stringify({ username, password }),
    });
}

async function postLoginForm(username: string, password: string): Promise<Response> {
    const body = new URLSearchParams();
    body.set("username", username);
    body.set("password", password);

    return fetch(`${API_BASE_URL}/api/auth/login`, {
        method: "POST",
        headers: {
            "Content-Type": "application/x-www-form-urlencoded",
        },
        body,
    });
}

export async function login(username: string, password: string): Promise<LoginResponse> {
    let response = await postLoginJson(username, password);

    if (response.status === 400 || response.status === 415 || response.status === 422) {
        response = await postLoginForm(username, password);
    }

    if (response.status === 401) {
        throw new Error("Неверный логин или пароль.");
    }
    if (!response.ok) {
        const message = await readErrorMessage(response);
        throw new Error(message || `HTTP ${response.status}`);
    }

    const data = (await response.json()) as LoginResponse;

    if (!data.access_token) {
        throw new Error("Login response does not contain access_token");
    }

    return data;
}

export function getCurrentPrincipal(token?: string): Promise<CurrentPrincipal> {
    const headers = token ? { Authorization: "Bearer " + token } : undefined;
    return request<CurrentPrincipal>("/api/me", { headers });
}

export function getWebBuildInfo(): BuildInfo | null {
    const embedded: string | undefined = import.meta.env.VITE_BUILD_INFO;
    if (!embedded) return null;

    try {
        return JSON.parse(embedded) as BuildInfo;
    } catch {
        return null;
    }
}

export type CurrentAccountUpdateRequest = {
    display_name: string;
    password?: string;
};

export function updateCurrentAccount(
    payload: CurrentAccountUpdateRequest,
): Promise<CurrentPrincipal> {
    return request<CurrentPrincipal>("/api/me", {
        method: "PATCH",
        body: JSON.stringify(payload),
    });
}

export function getClassrooms(includeInactive = false): Promise<Classroom[]> {
    return request<Classroom[]>(`/api/classrooms${includeInactive ? "?include_inactive=true" : ""}`);
}

export type DeviceOverviewRow = {
    id: number;
    classroom_id: number;
    classroom_name: string;
    name: string;
    hostname?: string | null;
    mac_address: string;
    ip: string | null;
    online: boolean;
    current_user_known: boolean;
    current_user: string | null;
    last_seen_at: string | null;
    kind: "pc" | "non-pc" | "observed";
    powered_on: boolean;
    wan_blocked: boolean | null;
    screen_blocked: boolean | null;
    wan_protected: boolean;
    veyon_bulk_protected: boolean;
    wol_protected: boolean;
};

export function getDeviceOverview(signal?: AbortSignal): Promise<DeviceOverviewRow[]> {
    return request("/api/devices/overview", {signal});
}

export type OverviewPowerAction = "wake" | "power-down" | "reboot" | "wan-block" | "wan-allow"
    | Parameters<typeof runVeyonAction>[1];

export function runOverviewPower(action: OverviewPowerAction, deviceIds: number[]): Promise<VeyonBulkActionResult> {
    return request("/api/devices/overview/power", {method: "POST", body: JSON.stringify({action, device_ids: deviceIds})});
}

export function getClassroomDashboard(classroomId: number | null): Promise<ClassroomDashboard> {
    return request<ClassroomDashboard>(`/api/classrooms/${classroomId}/dashboard`);
}

export type WakeResult = {
    skipped_count?: number;
    sent_count: number;
    failed_count: number;
    results: { device_id: number; mac_address: string; sent: boolean; error: string | null }[];
};

export function wakeDevice(deviceId: number): Promise<WakeResult> {
    return request(`/api/devices/${deviceId}/wake`, { method: "POST" });
}

export function wakeClassroom(classroomId: number): Promise<WakeResult> {
    return request(`/api/classrooms/${classroomId}/wake-all`, { method: "POST" });
}

export function blockDeviceWan(deviceId: number): Promise<unknown> {
    return request(`/api/devices/${deviceId}/wan/block`, {
        method: "POST",
    });
}

export function allowDeviceWan(deviceId: number): Promise<unknown> {
    return request(`/api/devices/${deviceId}/wan/allow`, {
        method: "POST",
    });
}

export function blockClassroomWan(classroomId: number): Promise<unknown> {
    return request(`/api/classrooms/${classroomId}/wan/block-all`, {
        method: "POST",
    });
}

export function allowClassroomWan(classroomId: number): Promise<unknown> {
    return request(`/api/classrooms/${classroomId}/wan/allow-all`, {
        method: "POST",
    });
}

export function getClassroomCameraLink(
    classroomId: number,
    cameraId: number,
    quality: CameraQuality,
    kind: "web" | "rtsp",
): Promise<{url: string}> {
    const query = new URLSearchParams({quality, kind});
    return request(`/api/classrooms/${classroomId}/cameras/${cameraId}/link?${query}`, {cache: "no-store"});
}

export function createClassroomCameraSession(
    classroomId: number,
    cameraId: number,
    quality: CameraQuality,
): Promise<CameraSessionResponse> {
    return request<CameraSessionResponse>(
        `/api/classrooms/${classroomId}/cameras/${cameraId}/session`,
        {
            method: "POST",
            body: JSON.stringify({ quality }),
        },
    );
}

export type CameraControlAction = "up" | "down" | "left" | "right" | "zoom_in" | "zoom_out" | "home" | "save_home" | "light";

export type CameraControls = {
    pan_tilt: boolean;
    zoom: boolean;
    home: boolean;
    save_home: boolean;
    light: boolean;
    light_on: boolean | null;
};

export function getCameraControls(classroomId: number, cameraId: number, quality: CameraQuality, signal: AbortSignal) {
    return request<CameraControls>(`/api/classrooms/${classroomId}/cameras/${cameraId}/control?quality=${quality}`, {signal});
}

export function sendCameraControl(classroomId: number, cameraId: number, quality: CameraQuality, action: CameraControlAction, lightOn?: boolean) {
    return request<CameraControls>(`/api/classrooms/${classroomId}/cameras/${cameraId}/control`, {
        method: "POST",
        body: JSON.stringify({quality, action, light_on: lightOn}),
    });
}

export type CameraInformation = {
    sections: {
        name: string;
        entries: {operation: string; target: string | null; data: Record<string, unknown>}[];
    }[];
    unavailable_requests: number;
    partial: boolean;
};

export function getClassroomCameraInformation(classroomId: number, cameraId: number, signal: AbortSignal) {
    return request<CameraInformation>(`/api/classrooms/${classroomId}/cameras/${cameraId}/info`, {signal});
}

export function refreshClassroomCameraProfiles(
    classroomId: number,
    cameraId: number,
    signal: AbortSignal,
): Promise<CameraQualityInfo> {
    return request(`/api/classrooms/${classroomId}/cameras/${cameraId}/refresh-profiles`, {method: "POST", signal});
}

function cameraSessionPath(classroomId: number, sessionId: string): string {
    return `/api/classrooms/${classroomId}/camera-sessions/${encodeURIComponent(sessionId)}`;
}

export function sendCameraOffer(classroomId: number, sessionId: string, sdp: string, signal: AbortSignal) {
    return request<{sdp: string}>(`${cameraSessionPath(classroomId, sessionId)}/offer`, {
        method: "POST",
        body: JSON.stringify({sdp}),
        signal,
    });
}

export function renewCameraSession(classroomId: number, sessionId: string, signal: AbortSignal) {
    return request<undefined>(`${cameraSessionPath(classroomId, sessionId)}/heartbeat`, {method: "POST", signal});
}

export function deleteCameraSession(classroomId: number, sessionId: string) {
    return request<undefined>(cameraSessionPath(classroomId, sessionId), {method: "DELETE", keepalive: true});
}

export type PinObservedDeviceRequest = {
    mac_address: string;
    inventory_name?: string | null;
    row_index?: number | null;
    column_index?: number | null;
    wan_protected?: boolean;
    veyon_bulk_protected?: boolean;
    wol_protected?: boolean;
    is_non_pc?: boolean;
    hidden_from_overview?: boolean;
};

export type DeleteObservedDevicesResponse = {
    deleted_ids: number[];
    deleted_count: number;
};

export function deleteObservedDevice(
    classroomId: number,
    observedDeviceId: number,
): Promise<DeleteObservedDevicesResponse> {
    return request<DeleteObservedDevicesResponse>(
        `/api/admin/classrooms/${classroomId}/observed-devices/${observedDeviceId}/delete`,
        {
            method: "POST",
        },
    );
}

export function cleanupStaleObservedDevices(
    classroomId: number,
): Promise<DeleteObservedDevicesResponse> {
    return request<DeleteObservedDevicesResponse>(
        `/api/admin/classrooms/${classroomId}/observed-devices/cleanup-stale`,
        {
            method: "POST",
        },
    );
}

export function cleanupAllObservedDevices(
    classroomId: number,
): Promise<DeleteObservedDevicesResponse> {
    return request<DeleteObservedDevicesResponse>(
        `/api/admin/classrooms/${classroomId}/observed-devices/cleanup-all`,
        { method: "POST" },
    );
}

export function pinObservedDevice(
    classroomId: number,
    payload: PinObservedDeviceRequest,
): Promise<unknown> {
    return request(
        `/api/admin/classrooms/${classroomId}/devices/pin-observed`,
        {
            method: "POST",
            body: JSON.stringify(payload),
        },
    );
}

export type UpdateDeviceRequest = {
    inventory_name?: string | null;
    row_index?: number | null;
    column_index?: number | null;
    wan_protected?: boolean;
    veyon_bulk_protected?: boolean;
    wol_protected?: boolean;
    is_non_pc?: boolean;
    hidden_from_overview?: boolean;
};

export function updateDevice(
    deviceId: number,
    payload: UpdateDeviceRequest,
): Promise<unknown> {
    return request(`/api/admin/devices/${deviceId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
    });
}

export type DeviceGridEdge = "top" | "bottom" | "left" | "right";

export function placeDeviceAtGridEdge(classroomId: number, deviceId: number, edge: DeviceGridEdge, lane: number): Promise<unknown> {
    return request(`/api/admin/classrooms/${classroomId}/devices/${deviceId}/grid-edge`, {
        method: "POST",
        body: JSON.stringify({edge, lane}),
    });
}

export function unpinDevice(deviceId: number): Promise<unknown> {
    return request(`/api/admin/devices/${deviceId}/unpin`, {
        method: "POST",
    });
}

export type ClassroomCreateRequest = {
    name: string;
    router_id?: number;
    subnet_cidr: string;
    vlan_id?: number | null;
    display_order?: number;
    is_active?: boolean;
    is_service?: boolean;
};

export type ClassroomUpdateRequest = {
    name?: string;
    router_id?: number;
    subnet_cidr?: string;
    vlan_id?: number | null;
    display_order?: number;
    is_active?: boolean;
    is_service?: boolean;
};

export function reorderClassrooms(ids: number[], includeInactive: boolean): Promise<Classroom[]> {
    return request("/api/admin/classrooms/reorder", {
        method: "POST",
        body: JSON.stringify({ids, include_inactive: includeInactive}),
    });
}

export function deleteClassroom(classroomId: number): Promise<{deleted: boolean}> {
    return request(`/api/admin/classrooms/${classroomId}`, {method: "DELETE", body: JSON.stringify({confirmed: true})});
}

export function createClassroom(
    payload: ClassroomCreateRequest,
): Promise<Classroom> {
    return request<Classroom>("/api/admin/classrooms", {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

export function updateClassroom(
    classroomId: number,
    payload: ClassroomUpdateRequest,
): Promise<Classroom> {
    return request<Classroom>(`/api/admin/classrooms/${classroomId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
    });
}

export type CameraOnvifEndpoint = {host: string; port: number; username: string};

export type AdminClassroomCamera = {
    onvif?: CameraOnvifEndpoint | null;
    qualities?: CameraQuality[];
    quality_resolutions?: Partial<Record<CameraQuality, string>>;
    id: number;
    classroom_id: number;
    name: string;
    sort_order: number;
    is_enabled: boolean;
    rtsp_main_stream: string | null;
    rtsp_sub_stream: string | null;
    default_quality: CameraQuality;
};

export type AdminClassroomCameraCreateRequest = {
    name: string;
    is_enabled: boolean;
    onvif?: (CameraOnvifEndpoint & {password: string}) | null;
    rtsp_main_stream?: string | null;
    rtsp_sub_stream?: string | null;
    default_quality?: CameraQuality;
    refresh_onvif?: boolean;
};

export type AdminClassroomCameraUpdateRequest = {
    onvif?: (CameraOnvifEndpoint & {password: string}) | null;
    name?: string;
    sort_order?: number;
    is_enabled?: boolean;
    rtsp_main_stream?: string | null;
    rtsp_sub_stream?: string | null;
    default_quality?: CameraQuality;
    refresh_onvif?: boolean;
};

export type CameraQualityInfo = Pick<ClassroomCamera, "qualities" | "quality_resolutions" | "default_quality">;

export function testAdminClassroomCamera(
    classroomId: number,
    cameraId: number | undefined,
    payload: Omit<AdminClassroomCameraCreateRequest, "name" | "sort_order" | "is_enabled">,
): Promise<CameraQualityInfo> {
    const query = cameraId === undefined ? "" : `?camera_id=${cameraId}`;
    return request(`/api/admin/classrooms/${classroomId}/cameras/test${query}`, {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

export function getAdminClassroomCameras(
    classroomId: number,
): Promise<AdminClassroomCamera[]> {
    return request<AdminClassroomCamera[]>(`/api/admin/classrooms/${classroomId}/cameras`);
}

export function createAdminClassroomCamera(
    classroomId: number,
    payload: AdminClassroomCameraCreateRequest,
): Promise<AdminClassroomCamera> {
    return request<AdminClassroomCamera>(`/api/admin/classrooms/${classroomId}/cameras`, {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

export function reorderAdminClassroomCameras(
    classroomId: number,
    cameraIds: number[],
): Promise<AdminClassroomCamera[]> {
    return request(`/api/admin/classrooms/${classroomId}/cameras/reorder`, {
        method: "POST",
        body: JSON.stringify({camera_ids: cameraIds}),
    });
}

export function updateAdminClassroomCamera(
    classroomId: number,
    cameraId: number,
    payload: AdminClassroomCameraUpdateRequest,
): Promise<AdminClassroomCamera> {
    return request<AdminClassroomCamera>(`/api/admin/classrooms/${classroomId}/cameras/${cameraId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
    });
}

export function deleteAdminClassroomCamera(classroomId: number, cameraId: number): Promise<undefined> {
    return request<undefined>(`/api/admin/classrooms/${classroomId}/cameras/${cameraId}`, {
        method: "DELETE",
    });
}

export type AdminRole = {
    id: number;
    name: string;
};

export type AdminUser = {
    id: number;
    username: string;
    display_name: string;
    role: string;
    is_active: boolean;
    classroom_ids: number[];
    created_at: string;
    updated_at: string;
    last_login_at: string | null;
};

export type AdminUserCreateRequest = {
    username: string;
    password: string;
    display_name: string;
    role: string;
    is_active: boolean;
    classroom_ids: number[];
};

export type AdminUserUpdateRequest = {
    username?: string;
    password?: string;
    display_name?: string;
    role?: string;
    is_active?: boolean;
};

export type AdminWorkstation = {
    id: number;
    name: string;
    ip_address: string;
    role: string;
    is_active: boolean;
    classroom_ids: number[];
    created_at: string;
    updated_at: string;
    last_seen_at: string | null;
};

export type AdminWorkstationCreateRequest = {
    name: string;
    ip_address: string;
    role: string;
    is_active: boolean;
    classroom_ids: number[];
};

export type AdminWorkstationUpdateRequest = {
    name?: string;
    ip_address?: string;
    role?: string;
    is_active?: boolean;
};

export function getAdminRoles(): Promise<AdminRole[]> {
    return request<AdminRole[]>("/api/admin/roles");
}

export type ClassroomDirectoryEntry = Pick<Classroom, "id" | "name" | "is_active">;
export function getAdminClassroomDirectory(): Promise<ClassroomDirectoryEntry[]> {
    return request("/api/admin/classrooms/directory");
}

export function getAdminUsers(): Promise<AdminUser[]> {
    return request<AdminUser[]>("/api/admin/users");
}

export function createAdminUser(
    payload: AdminUserCreateRequest,
): Promise<AdminUser> {
    return request<AdminUser>("/api/admin/users", {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

export function updateAdminUser(
    userId: number,
    payload: AdminUserUpdateRequest,
): Promise<AdminUser> {
    return request<AdminUser>(`/api/admin/users/${userId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
    });
}

export function updateAdminUserClassrooms(
    userId: number,
    classroomIds: number[],
): Promise<AdminUser> {
    return request<AdminUser>(`/api/admin/users/${userId}/classrooms`, {
        method: "POST",
        body: JSON.stringify({ classroom_ids: classroomIds }),
    });
}

export function getAdminWorkstations(): Promise<AdminWorkstation[]> {
    return request<AdminWorkstation[]>("/api/admin/workstations");
}

export function createAdminWorkstation(
    payload: AdminWorkstationCreateRequest,
): Promise<AdminWorkstation> {
    return request<AdminWorkstation>("/api/admin/workstations", {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

export function updateAdminWorkstation(
    workstationId: number,
    payload: AdminWorkstationUpdateRequest,
): Promise<AdminWorkstation> {
    return request<AdminWorkstation>(`/api/admin/workstations/${workstationId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
    });
}

export function updateAdminWorkstationClassrooms(
    workstationId: number,
    classroomIds: number[],
): Promise<AdminWorkstation> {
    return request<AdminWorkstation>(
        `/api/admin/workstations/${workstationId}/classrooms`,
        {
            method: "POST",
            body: JSON.stringify({ classroom_ids: classroomIds }),
        },
    );
}

export type AdminRouter = {
    id: number;
    name: string;
    veyon_callback_url?: string | null;
    veyon_demo_host?: string | null;
    veyon_demo_port?: number;
    api_host: string;
    api_port: number;
    api_use_ssl: boolean;
    api_verify_tls: boolean;
    api_username: string;
    is_enabled: boolean;
    poll_enabled: boolean;
    sync_enabled: boolean;
    poll_interval_seconds: number;
    created_at: string;
    updated_at: string;
};

export type AdminRouterCreateRequest = {
    name: string;
    veyon_callback_url?: string | null;
    veyon_demo_host?: string | null;
    veyon_demo_port?: number;
    api_host: string;
    api_port: number;
    api_use_ssl: boolean;
    api_verify_tls: boolean;
    api_username: string;
    api_password: string;
    is_enabled: boolean;
    poll_enabled: boolean;
    sync_enabled: boolean;
    poll_interval_seconds: number;
};

export type AdminRouterUpdateRequest = Partial<AdminRouterCreateRequest>;

export type AdminRouterServiceStatus = {
    id: number;
    router_id: number;
    service_name: string;
    worker_id: string | null;
    status: string;
    is_running: boolean;
    heartbeat_at: string | null;
    last_started_at: string | null;
    last_attempt_at: string | null;
    last_success_at: string | null;
    last_error_at: string | null;
    last_error: string | null;
    consecutive_failures: number;
    details: Record<string, unknown>;
    updated_at: string;
};

export type AdminRouterStatusItem = {
    router: AdminRouter;
    services: AdminRouterServiceStatus[];
};

export type AdminRouterTestConnectionResponse = {
    ok: boolean;
    router_id: number | null;
    base_url: string;
    checked_url: string;
    verify_tls: boolean;
    status_code: number | null;
    error: string | null;
    redirect_location: string | null;
    response_preview: string | null;
    resource: Record<string, unknown> | null;
    identity: Record<string, unknown> | null;
};

export type AdminRouterPollNowResponse = {
    ok: boolean;
    router_id: number;
    router_name: string;
    leases_count: number | null;
    snapshot_published: boolean | null;
    duration_ms: number | null;
    error: string | null;
    details: Record<string, unknown> | null;
};

export type AdminRouterSyncNowResponse = {
    ok: boolean;
    router_id: number;
    router_name: string;
    policy_generation: number | null;
    desired_count: number | null;
    added_count: number | null;
    removed_count: number | null;
    updated_count: number | null;
    connections_killed_count: number | null;
    duration_ms: number | null;
    error: string | null;
    details: Record<string, unknown> | null;
};

export type AdminRouterCapabilityResult = {
    name: string;
    label: string;
    ok: boolean;
    method: string;
    path: string;
    status_code: number | null;
    error: string | null;
    redirect_location: string | null;
    response_preview: string | null;
    item_count: number | null;
};

export type AdminRouterCapabilitiesResponse = {
    ok: boolean;
    router_id: number | null;
    base_url: string;
    verify_tls: boolean;
    capabilities: AdminRouterCapabilityResult[];
};

export function getAdminRouters(): Promise<AdminRouter[]> {
    return request<AdminRouter[]>("/api/admin/routers");
}

export function createAdminRouter(
    payload: AdminRouterCreateRequest,
): Promise<AdminRouter> {
    return request<AdminRouter>("/api/admin/routers", {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

export function updateAdminRouter(
    routerId: number,
    payload: AdminRouterUpdateRequest,
): Promise<AdminRouter> {
    return request<AdminRouter>(`/api/admin/routers/${routerId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
    });
}

export function getAdminRoutersStatus(): Promise<AdminRouterStatusItem[]> {
    return request<AdminRouterStatusItem[]>("/api/admin/routers/status");
}

export function getAdminRouterStatus(routerId: number): Promise<AdminRouterServiceStatus[]> {
    return request<AdminRouterServiceStatus[]>(`/api/admin/routers/${routerId}/status`);
}

export function testAdminRouterConnection(routerId: number): Promise<AdminRouterTestConnectionResponse> {
    return request<AdminRouterTestConnectionResponse>(`/api/admin/routers/${routerId}/test-connection`, {
        method: "POST",
    });
}

export function checkAdminRouterCapabilities(routerId: number): Promise<AdminRouterCapabilitiesResponse> {
    return request<AdminRouterCapabilitiesResponse>(`/api/admin/routers/${routerId}/check-capabilities`, {
        method: "POST",
    });
}

export function pollAdminRouterNow(routerId: number): Promise<AdminRouterPollNowResponse> {
    return request<AdminRouterPollNowResponse>(`/api/admin/routers/${routerId}/poll-now`, {
        method: "POST",
    });
}

export function syncAdminRouterNow(routerId: number): Promise<AdminRouterSyncNowResponse> {
    return request<AdminRouterSyncNowResponse>(`/api/admin/routers/${routerId}/sync-now`, {
        method: "POST",
    });
}

export type MaintenanceContainerStatus = {
    id: string;
    name: string;
    image: string;
    state: string;
    state_label: string;
    health: string | null;
    docker_status: string;
    cpu_percent: number | null;
    memory_usage_bytes: number | null;
    memory_limit_bytes: number | null;
    memory_percent: number | null;
    disk_size_bytes?: number | null;
    disk_writable_bytes?: number | null;
    disk_read_bytes?: number | null;
    disk_write_bytes?: number | null;
    network_rx_bytes?: number | null;
    network_tx_bytes?: number | null;
    started_at: string | null;
    restart_error?: string | null;
};

export type MaintenanceHostResources = {
    cpu_total_cores: number | null;
    cpu_used_cores: number | null;
    memory_total_bytes: number | null;
    memory_used_bytes: number | null;
};

export type DockerVolumeStatus = {
    name: string;
    size_bytes: number | null;
    mounts: { container: string; destination: string }[];
};

export type MaintenanceDiskResources = {
    total_bytes: number;
    used_bytes: number;
    container_bytes: number;
    image_bytes: number;
    cache_bytes: number;
    volume_bytes: number;
    partial: boolean;
};

export type MaintenanceContainersResponse = {
    containers: MaintenanceContainerStatus[];
    host?: MaintenanceHostResources;
    volumes?: DockerVolumeStatus[] | null;
    disk?: MaintenanceDiskResources | null;
};

export function getMaintenanceContainers(): Promise<MaintenanceContainersResponse> {
    return request<MaintenanceContainersResponse>("/api/admin/maintenance/containers");
}

export function restartMaintenanceContainer(containerId: string): Promise<{
    container_id: string;
    container_name: string;
    accepted: boolean;
}> {
    return request(`/api/admin/maintenance/containers/${encodeURIComponent(containerId)}/restart`, {
        method: "POST",
    });
}

export type MaintenanceContainerLogsResponse = {
    container_id: string;
    container_name: string | null;
    tail: number | "all";
    logs: string;
};

export function getMaintenanceContainerLogs(
    containerId: string,
    tail: 100 | 1000 | 10000 | "all",
): Promise<MaintenanceContainerLogsResponse> {
    return request<MaintenanceContainerLogsResponse>(
        `/api/admin/maintenance/containers/${encodeURIComponent(containerId)}/logs?tail=${tail}`,
    );
}

export type MaintenanceDatabaseRestoreResponse = {
    restored: boolean;
    filename: string;
    size_bytes: number;
    databases: string[];
};

export async function downloadMaintenanceDatabaseBackup(): Promise<{ blob: Blob; filename: string | null }> {
    const response = await fetchAuthenticated("/api/admin/maintenance/backups/database");

    if (!response.ok) {
        const message = await readErrorMessage(response);
        throw new Error(message || `HTTP ${response.status}`);
    }

    return {
        blob: await response.blob(),
        filename: extractFilenameFromContentDisposition(response.headers.get("Content-Disposition")),
    };
}

export async function uploadMaintenanceDatabaseBackup(
    file: File,
): Promise<MaintenanceDatabaseRestoreResponse> {
    const body = new FormData();
    body.append("file", file);

    const response = await fetchAuthenticated("/api/admin/maintenance/backups/database", {
        method: "POST",
        body,
    });

    if (!response.ok) {
        const message = await readErrorMessage(response);
        throw new Error(message || `HTTP ${response.status}`);
    }

    const data: unknown = await response.json();
    return data as MaintenanceDatabaseRestoreResponse;
}

function extractFilenameFromContentDisposition(value: string | null): string | null {
    if (!value) {
        return null;
    }

    const encodedMatch = value.match(/filename\*=UTF-8''([^;]+)/i);
    if (encodedMatch?.[1]) {
        try {
            return decodeURIComponent(encodedMatch[1].trim());
        } catch {
            return encodedMatch[1].trim();
        }
    }

    const quotedMatch = value.match(/filename="([^"]+)"/i);
    if (quotedMatch?.[1]) {
        return quotedMatch[1].trim();
    }

    const plainMatch = value.match(/filename=([^;]+)/i);
    return plainMatch?.[1]?.trim() || null;
}


const pendingVeyonStatus = new Map<number, Promise<{configured: boolean}>>();
export function getClassroomVeyonStatus(classroomId: number): Promise<{configured: boolean}> {
    const pending = pendingVeyonStatus.get(classroomId);
    if (pending) return pending;
    const operation = request<{configured: boolean}>(`/api/classrooms/${classroomId}/veyon/status`)
        .finally(() => pendingVeyonStatus.delete(classroomId));
    pendingVeyonStatus.set(classroomId, operation);
    return operation;
}

export type VeyonKeyInfo = { configured: boolean; key_name: string; router_override?: boolean };
export function getVeyonKey(scope: "router" | "classroom", id: number): Promise<VeyonKeyInfo> {
    return request(`/api/admin/veyon/keys/${scope}/${id}`);
}
export function saveVeyonKey(scope: "router" | "classroom", id: number, keyName: string, privateKey: string): Promise<VeyonKeyInfo> {
    return request(`/api/admin/veyon/keys/${scope}/${id}`, {method: "PUT", body: JSON.stringify({key_name: keyName, private_key: privateKey})});
}
export function deleteVeyonKey(scope: "router" | "classroom", id: number): Promise<VeyonKeyInfo> {
    return request(`/api/admin/veyon/keys/${scope}/${id}`, {method: "DELETE"});
}
type LdapScope = "router" | "classroom";
export type LdapProfile = {host: string; port: number; base_dn: string; bind_user: string; ca_pem: string};
type LdapProfileInfo = {profile: LdapProfile | null; source: LdapScope | null};

export function getLdapProfile(scope: LdapScope, id: number): Promise<LdapProfileInfo> {
    return request(`/api/admin/ldap/profiles/${scope}/${id}`);
}

export function saveLdapProfile(scope: LdapScope, id: number, profile: LdapProfile & {password?: string}): Promise<LdapProfileInfo> {
    return request(`/api/admin/ldap/profiles/${scope}/${id}`, {method: "PUT", body: JSON.stringify(profile)});
}

export function testLdapProfile(scope: LdapScope, id: number, profile: LdapProfile & {password?: string}): Promise<{ok: true} | {ok: false; code: string; message: string}> {
    return request(`/api/admin/ldap/profiles/${scope}/${id}/test`, {method: "POST", body: JSON.stringify(profile)});
}

export function deleteLdapProfile(scope: LdapScope, id: number): Promise<LdapProfileInfo> {
    return request(`/api/admin/ldap/profiles/${scope}/${id}`, {method: "DELETE"});
}

export function refreshVeyonScreen(deviceId: number, signal?: AbortSignal): Promise<{accepted: boolean}> {
    return request(`/api/devices/${deviceId}/veyon/refresh`, {method: "POST", signal});
}

export async function getVeyonFrame(deviceId: number, signal: AbortSignal, width?: number, quality?: number): Promise<Blob> {
    const params = new URLSearchParams();
    if (width !== undefined) params.set("width", String(width));
    if (quality !== undefined) params.set("quality", String(quality));
    const response = await fetchAuthenticated(`/api/devices/${deviceId}/veyon/frame${params.size ? `?${params}` : ""}`, {
        signal, cache: "no-store",
    });
    if (!response.ok) throw new Error(await readErrorMessage(response));
    if (!response.headers.get("content-type")?.startsWith("image/")) throw new Error("Сервис не вернул изображение экрана");
    return response.blob();
}
export async function getVeyonSnapshot(deviceId: number, signal: AbortSignal): Promise<Blob> {
    const response = await fetchAuthenticated(`/api/devices/${deviceId}/veyon/snapshot`, {
        signal, cache: "no-store",
    });
    if (!response.ok) throw new Error(await readErrorMessage(response));
    if (response.headers.get("content-type")?.split(";", 1)[0].toLowerCase() !== "image/png") throw new Error("Сервис не вернул снимок PNG");
    return response.blob();
}
export function powerVeyonDevice(deviceId: number, action: "power-down" | "reboot"): Promise<{accepted: boolean}> {
    return request(`/api/devices/${deviceId}/veyon/${action}`, {method: "POST"});
}
export type VeyonBulkPowerAction = "power-down" | "reboot" | "install-updates-and-power-down";
export function powerVeyonClassroom(classroomId: number, action: VeyonBulkPowerAction): Promise<VeyonBulkActionResult> {
    return request(`/api/classrooms/${classroomId}/veyon/${action}-all`, {method: "POST", body: JSON.stringify({confirmed: true})});
}


export type VeyonInputEvent =
    | {type: "key"; key: number; pressed: boolean}
    | {type: "pointer"; x: number; y: number; buttons: number};
export type VeyonDeviceAction = "install-updates-and-power-down" | "power-down-confirmed" | "power-down-delayed" | "login" | "logout" | "screen-off" | "screen-on" | "message" | "website" | "command";
export function runVeyonAction(deviceId: number, payload: {action: VeyonDeviceAction; text?: string; username?: string; password?: string; seconds?: number; confirmed?: boolean}): Promise<{accepted: boolean}> {
    return request(`/api/devices/${deviceId}/veyon/action`, {method: "POST", body: JSON.stringify(payload)});
}
export type VeyonBulkActionResult = {
    queued_count?: number;
    accepted_count: number; failed_count: number; skipped_count: number; timeout_count?: number;
    results: {device_id: number; accepted: boolean; error: string | null}[];
};
export function runVeyonClassroomAction(classroomId: number, payload: Parameters<typeof runVeyonAction>[1]): Promise<VeyonBulkActionResult> {
    return request(`/api/classrooms/${classroomId}/veyon/action`, {method: "POST", body: JSON.stringify({...payload, confirmed: true})});
}
export type VeyonShortcut = "escape" | "ctrl-alt-delete";
export function veyonShortcut(deviceId: number, shortcut: VeyonShortcut, token: string): Promise<{accepted: boolean}> {
    return request(`/api/devices/${deviceId}/veyon/shortcut/${shortcut}`, {method: "POST", body: JSON.stringify({token})});
}
export function veyonControl(deviceId: number, action: "start" | "input" | "stop", payload: {token?: string; events?: VeyonInputEvent[]}): Promise<{token?: string; accepted?: boolean}> {
    return request(`/api/devices/${deviceId}/veyon/control/${action}`, {
        method: "POST", body: JSON.stringify(payload), keepalive: action === "stop",
    });
}


export type CommandOutputJob = {
    id: string; classroom_id: number; created_at: number; deadline: number;
    skipped_count: number; finished: boolean;
    results: {device_id: number; name: string; host: string; state: "pending" | "completed" | "timed_out";
        result_received: boolean; dispatch_error: string | null; stdout: string; stderr: string; exit_code: number | null;
        stdout_truncated: boolean; stderr_truncated: boolean}[];
};
export function startOutputCommand(scope: "devices" | "classrooms", id: number, command: string, deviceIds?: number[]): Promise<CommandOutputJob> {
    return request(`/api/${scope}/${id}/veyon/command-with-output`, {method: "POST", body: JSON.stringify({command, confirmed: true, device_ids: deviceIds})});
}
export function getOutputCommand(jobId: string, signal?: AbortSignal): Promise<CommandOutputJob> {
    return request(`/api/veyon/command-jobs/${encodeURIComponent(jobId)}`, {signal});
}

export function deleteAdminAccount(kind: "users" | "workstations", id: number): Promise<{deleted: boolean}> {
    return request(`/api/admin/${kind}/${id}`, {method: "DELETE", body: JSON.stringify({confirmed: true})});
}

export type DemonstrationStatus = {
    id: string; active: boolean; ready: boolean; skipped_count?: number; error?: string | null; direct_count?: number; relay_count?: number;
    results: {device_id: number; accepted: boolean; timed_out?: boolean; error?: string}[];
};
export function getDemoSources(classroomId: number): Promise<{id: number; name: string}[]> {
    return request(`/api/classrooms/${classroomId}/veyon/demo-sources`);
}
export function startDemonstration(scope: "devices" | "classrooms", id: number, fullscreen: boolean, sourceDeviceId?: number, deviceIds?: number[]): Promise<DemonstrationStatus> {
    return request(`/api/${scope}/${id}/veyon/demonstrations`, {method: "POST", body: JSON.stringify({
        mode: fullscreen ? "demo-fullscreen" : "demo-window", source_device_id: sourceDeviceId ?? null, confirmed: true, device_ids: deviceIds})});
}
export function getDemonstration(id: string): Promise<DemonstrationStatus> {
    return request(`/api/veyon/demonstrations/${encodeURIComponent(id)}`);
}
export function touchDemonstration(id: string): Promise<unknown> {
    return request(`/api/veyon/demonstrations/${encodeURIComponent(id)}/heartbeat`, {method: "POST"});
}
export function stopDemonstration(id: string): Promise<unknown> {
    return request(`/api/veyon/demonstrations/${encodeURIComponent(id)}`, {method: "DELETE", keepalive: true});
}
export function sendDemonstrationFrame(id: string, frame: Blob): Promise<unknown> {
    return request(`/api/veyon/demonstrations/${encodeURIComponent(id)}/frame`, {method: "POST", headers: {"Content-Type": "image/jpeg"}, body: frame});
}
