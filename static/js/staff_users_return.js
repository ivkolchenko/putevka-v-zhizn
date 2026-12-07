(() => {
    const storageKey = "staff_users_list_query";
    const isUsersList = document.currentScript.hasAttribute("data-staff-users-list");

    window.addEventListener("pageshow", () => {
        try {
            if (isUsersList) {
                sessionStorage.setItem(storageKey, window.location.search);
                return;
            }

            const query = sessionStorage.getItem(storageKey) || "";
            for (const link of document.querySelectorAll("[data-staff-users-return]")) {
                const url = new URL(link.href);
                url.search = query;
                link.href = url.href;
            }
        } catch (error) {
            if (error.name !== "SecurityError" && error.name !== "QuotaExceededError") {
                throw error;
            }
        }
    });
})();
