
document.addEventListener("DOMContentLoaded", () => {

    const loginForm = document.getElementById("login-form");
    const nameInput = document.getElementById("login-name");
    const emailInput = document.getElementById("login-email");
    const loginButton = document.getElementById("login-btn");
    const messageBox = document.getElementById("login-message");

    function showMessage(message, type = "error") {
        messageBox.textContent = message;
        messageBox.className = "login-message " + type;
        messageBox.style.display = "block";
    }

    async function checkExistingSession() {
        try {
            const response = await fetch("/auth/me");

            if (response.ok) {
                window.location.replace("/");
            }
        } catch (error) {
            console.error("Session check failed:", error);
        }
    }

    loginForm.addEventListener("submit", async (event) => {
        event.preventDefault();

        const fullName = nameInput.value.trim();
        const email = emailInput.value.trim();

        if (fullName.length < 2 || fullName.length > 60) {
            showMessage("Please enter a valid full name.");
            return;
        }

        if (!email) {
            showMessage("Please enter your email address.");
            return;
        }

        const captchaResponse =
            document.querySelector(
                '[name="cf-turnstile-response"]'
            );

        const captchaToken = captchaResponse
            ? captchaResponse.value
            : "";

        if (!captchaToken) {
            showMessage("Please complete the CAPTCHA verification.");
            return;
        }

        loginButton.disabled = true;
        loginButton.textContent = "Verifying...";
        showMessage("Verifying your login. Please wait.", "info");

        try {
            const response = await fetch("/auth/login", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    full_name: fullName,
                    email: email,
                    captcha_token: captchaToken
                })
            });

            const result = await response.json();

            if (!response.ok) {
                throw new Error(
                    result.detail || "Login failed. Please try again."
                );
            }

            showMessage("Login successful! Redirecting...", "success");

            window.location.replace("/");

        } catch (error) {
            showMessage(error.message);

            if (window.turnstile) {
                window.turnstile.reset();
            }

        } finally {
            loginButton.disabled = false;
            loginButton.textContent = "Verify & Login";
        }
    });

    checkExistingSession();

});
