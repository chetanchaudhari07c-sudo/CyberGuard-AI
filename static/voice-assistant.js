
/* ==========================================
   CYBERGUARD AI - ADVANCED VOICE ASSISTANT
   Fixed: Automatic Voice Message Sending
========================================== */

(() => {
    "use strict";

    let recognition = null;
    let active = false;
    let listening = false;
    let speaking = false;
    let voiceOutput = true;
    let currentLanguage = "en-IN";
    let restartTimer = null;

    const input = () => document.getElementById("user-input");

    function status(message) {
        const el = document.getElementById("voice-status");
        if (el) el.textContent = message;
    }

    function detectLanguage(text) {
        if (/[\u0900-\u097F]/.test(text)) {
            return currentLanguage === "mr-IN" ? "mr-IN" : "hi-IN";
        }
        return "en-IN";
    }

    function sendVoiceMessage(text) {
        const chatInput = input();

        if (!chatInput) {
            status("Chat input not found.");
            return;
        }

        chatInput.value = text;
        chatInput.dispatchEvent(new Event("input", {
            bubbles: true
        }));

        status("📨 Sending your message...");

        if (typeof window.sendMessage === "function") {
            Promise.resolve(window.sendMessage()).catch(error => {
                status("Message sending failed: " + error.message);
            });
            return;
        }

        const sendButton =
            document.getElementById("send-btn") ||
            document.querySelector('[onclick*="sendMessage"]');

        if (sendButton) {
            sendButton.click();
            return;
        }

        status("Send function not found. Check script.js.");
    }

    function createRecognition() {
        const SR = window.SpeechRecognition ||
                   window.webkitSpeechRecognition;

        if (!SR) {
            status("Use Chrome or Edge for voice recognition.");
            return null;
        }

        const r = new SR();

        r.continuous = false;
        r.interimResults = false;
        r.maxAlternatives = 1;
        r.lang = currentLanguage;

        r.onstart = () => {
            listening = true;
            status("🎙️ Listening...");
        };

        r.onresult = event => {
            const text = event.results[0][0].transcript.trim();

            if (!text) {
                scheduleListening();
                return;
            }

            currentLanguage = detectLanguage(text);

            listening = false;
            sendVoiceMessage(text);
        };

        r.onerror = event => {
            listening = false;

            if (event.error === "not-allowed") {
                status("Please allow microphone access.");
            } else if (event.error !== "no-speech") {
                status("Voice error: " + event.error);
            }
        };

        r.onend = () => {
            listening = false;

            if (active && !speaking) {
                scheduleListening();
            }
        };

        return r;
    }

    function startListening() {
        if (!active || listening || speaking) return;

        if (!recognition) {
            recognition = createRecognition();
        }

        if (!recognition) return;

        recognition.lang = currentLanguage;

        try {
            recognition.start();
        } catch (error) {
            scheduleListening();
        }
    }

    function scheduleListening() {
        clearTimeout(restartTimer);

        if (!active || speaking) return;

        restartTimer = setTimeout(startListening, 1200);
    }

    function speak(text) {
        if (!voiceOutput || !text || !window.speechSynthesis) {
            scheduleListening();
            return;
        }

        window.speechSynthesis.cancel();

        const cleanText = text
            .replace(/```[\s\S]*?```/g, " ")
            .replace(/[*#_`]/g, "")
            .replace(/https?:\/\/\S+/g, "link");

        const utterance = new SpeechSynthesisUtterance(cleanText);

        utterance.lang = currentLanguage;
        utterance.rate = 1;
        utterance.pitch = 1;

        const voices = window.speechSynthesis.getVoices();
        const languageCode = currentLanguage.split("-")[0];

        const selectedVoice = voices.find(v =>
            v.lang.toLowerCase() === currentLanguage.toLowerCase()
        ) || voices.find(v =>
            v.lang.toLowerCase().startsWith(languageCode)
        );

        if (selectedVoice) {
            utterance.voice = selectedVoice;
        }

        utterance.onstart = () => {
            speaking = true;
            status("🔊 CyberGuard AI is speaking...");
        };

        utterance.onend = () => {
            speaking = false;
            status("🎙️ Listening for your next question...");
            scheduleListening();
        };

        utterance.onerror = () => {
            speaking = false;
            scheduleListening();
        };

        window.speechSynthesis.speak(utterance);
    }

    function toggleVoiceAssistant() {
        if (active) {
            stopVoiceAssistant();
            return;
        }

        active = true;
        status("Starting Voice Assistant...");
        startListening();
    }

    function stopVoiceAssistant() {
        active = false;
        listening = false;
        speaking = false;

        clearTimeout(restartTimer);

        if (recognition) {
            try {
                recognition.stop();
            } catch (error) {}
        }

        if (window.speechSynthesis) {
            window.speechSynthesis.cancel();
        }

        status("Voice Assistant stopped.");
    }

    function toggleSpeechOutput() {
        voiceOutput = !voiceOutput;

        const button = document.getElementById("speech-output-btn");

        if (button) {
            button.textContent = voiceOutput
                ? "🔊 Voice Output: ON"
                : "🔇 Voice Output: OFF";
        }

        if (!voiceOutput && window.speechSynthesis) {
            window.speechSynthesis.cancel();
            speaking = false;
        }
    }

    function onAIResponseComplete(text) {
        if (active) {
            speak(text);
        }
    }

    window.toggleVoiceAssistant = toggleVoiceAssistant;
    window.stopVoiceAssistant = stopVoiceAssistant;
    window.toggleSpeechOutput = toggleSpeechOutput;
    window.onAIResponseComplete = onAIResponseComplete;

})();
```