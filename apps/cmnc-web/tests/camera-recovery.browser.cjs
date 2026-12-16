const assert = require("node:assert/strict");
const { chromium } = require(process.env.CMNC_PLAYWRIGHT_MODULE || "playwright");

(async () => {
    const browser = await chromium.launch({executablePath: process.env.CMNC_TEST_CHROMIUM_PATH || undefined});
    try {
        for (const viewport of [{width: 390, height: 844}, {width: 1360, height: 900}]) {
            const page = await browser.newPage({viewport});
            const room = {id: 1, router_id: 1, name: "Fixture", is_active: true, subnet_cidr: "192.0.2.0/24"};
            let opened = 0;
            let closed = 0;
            let offers = 0;
            await page.route("**/api/**", async route => {
                const request = route.request();
                const path = new URL(request.url()).pathname;
                let data = {};
                if (path === "/api/me") {
                    data = {principal_type: "user", id: 1, role: "admin", display_name: "Fixture", classroom_ids: [1],
                        permissions: ["classrooms:read:all", "classrooms:manage"]};
                } else if (path === "/api/classrooms") {
                    data = [room];
                } else if (path === "/api/admin/routers") {
                    data = [];
                } else if (path.endsWith("/dashboard")) {
                    data = {classroom: room, devices: [], dynamic_devices: [],
                        cameras: [{id: 1, name: "Fixture", enabled: true, qualities: ["sub"], default_quality: "sub"}]};
                } else if (path.endsWith("/cameras/1/session")) {
                    data = {session_id: `fixture-${++opened}`, mode: "webrtc", quality: "sub", expires_in_seconds: 90};
                } else if (path.endsWith("/offer")) {
                    offers += 1;
                    assert.match(request.postDataJSON().sdp, /a=recvonly/);
                    return route.fulfill({status: 504, json: {detail: "Камера не ответила."}});
                } else if (request.method() === "DELETE" && path.includes("/camera-sessions/")) {
                    closed += 1;
                    return route.fulfill({status: 204});
                }
                return route.fulfill({json: data});
            });
            await page.goto(process.env.CMNC_CAMERA_TEST_URL || "http://127.0.0.1:5188");
            const camera = page.getByRole("button", {name: /Камера: Fixture/});
            await camera.click();
            await page.getByText("Камера не ответила.", {exact: true}).waitFor();
            assert.ok(await camera.getAttribute("aria-expanded") === "true");
            await page.waitForRequest(request => request.url().endsWith("/offer"));
            assert.ok(offers >= 1);
            assert.ok(opened >= 2 && closed >= 1, "A failed offer must release the old session and retry");
            const activeCount = opened;
            await camera.click();
            await page.waitForFunction(() => document.querySelector("video") === null);
            assert.equal(opened, activeCount);
            await page.close();
        }
    } finally {
        await browser.close();
    }
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
