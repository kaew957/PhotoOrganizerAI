package com.kaew957.photoorganizerai;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Interactive 8-Language Visual User Guide & Offline Smart-Intent / Optional AI API Search
 * for Android standalone APK. Loads baked bundle `assets/user_guide_bundle.json` synced from
 * `core/user_guide.py` during APK build so all 8 languages, SVG diagrams, and intents match 100%.
 */
public class GuideHelper {

    private static final String BUNDLE_ASSET = "user_guide_bundle.json";
    private static final Pattern TOKEN_RE = Pattern.compile("[a-z0-9]+|[\\u0e00-\\u0e7f]+|[\\u4e00-\\u9fff\\u3040-\\u30ff\\uac00-\\ud7af]+");

    private final Context appContext;
    private volatile JSONObject bundle;

    public GuideHelper(Context context) {
        this.appContext = context.getApplicationContext();
    }

    private synchronized JSONObject getBundle() {
        if (bundle != null) return bundle;
        try (InputStream is = appContext.getAssets().open(BUNDLE_ASSET);
             ByteArrayOutputStream baos = new ByteArrayOutputStream()) {
            byte[] buf = new byte[16384];
            int n;
            while ((n = is.read(buf)) > 0) baos.write(buf, 0, n);
            bundle = new JSONObject(baos.toString("UTF-8"));
        } catch (Exception e) {
            bundle = new JSONObject();
        }
        return bundle;
    }

    private String normalizeLang(String raw) {
        JSONObject b = getBundle();
        JSONArray langs = b.optJSONArray("supported_langs");
        Set<String> supported = new HashSet<>();
        if (langs != null) {
            for (int i = 0; i < langs.length(); i++) {
                supported.add(langs.optString(i, ""));
            }
        }
        if (supported.isEmpty()) {
            supported.add("th");
            supported.add("en");
        }
        String code = (raw == null ? "th" : raw.trim().toLowerCase(Locale.US));
        if (code.contains("-")) code = code.substring(0, code.indexOf('-'));
        if (code.contains("_")) code = code.substring(0, code.indexOf('_'));
        if (supported.contains(code)) return code;
        return supported.contains("en") ? "en" : "th";
    }

    public JSONObject getGuideContentJson(String lang) throws Exception {
        JSONObject b = getBundle();
        String code = normalizeLang(lang);
        JSONObject contentByLang = b.optJSONObject("content_by_lang");
        if (contentByLang != null) {
            JSONObject pack = contentByLang.optJSONObject(code);
            if (pack == null) pack = contentByLang.optJSONObject("en");
            if (pack != null) {
                return new JSONObject(pack.toString());
            }
        }
        return new JSONObject()
            .put("ok", true)
            .put("lang", code)
            .put("supported_langs", new JSONArray().put("th").put("en"))
            .put("ui", new JSONObject().put("title", "PhotoOrganizerAI Guide").put("no_results", "ไม่พบหัวข้อที่ตรงกับคำค้นหา"))
            .put("sections", new JSONArray());
    }

    private static List<String> tokenizeQuery(String text) {
        String low = text == null ? "" : text.trim().toLowerCase(Locale.US);
        if (low.isEmpty()) return Collections.emptyList();
        Matcher m = TOKEN_RE.matcher(low);
        LinkedHashSet<String> seen = new LinkedHashSet<>();
        while (m.find()) {
            String tok = m.group();
            if (!tok.isEmpty()) seen.add(tok);
        }
        return new ArrayList<>(seen);
    }

    private static double scoreIntent(String queryLow, List<String> tokens, JSONObject intent) {
        double score = 0.0;
        JSONArray kws = intent.optJSONArray("keywords");
        if (kws == null) return 0.0;
        for (int i = 0; i < kws.length(); i++) {
            String kwLow = kws.optString(i, "").trim().toLowerCase(Locale.US);
            if (kwLow.isEmpty()) continue;
            if (queryLow.contains(kwLow)) {
                score += 6.0 + Math.min(kwLow.length(), 20) * 0.25;
            } else {
                List<String> kwToks = tokenizeQuery(kwLow);
                for (String t : tokens) {
                    if (t.length() >= 2 && (kwLow.contains(t) || kwToks.contains(t))) {
                        score += 2.2;
                    }
                }
            }
        }
        return score;
    }

    private static double scoreSection(String queryLow, List<String> tokens, JSONObject sec, double intentBoost) {
        double score = intentBoost;
        if (sec == null) return score;
        String titleLow = sec.optString("title", "").toLowerCase(Locale.US);
        String summaryLow = sec.optString("summary", "").toLowerCase(Locale.US);
        String tipLow = sec.optString("tip", "").toLowerCase(Locale.US);
        StringBuilder stepsSb = new StringBuilder();
        JSONArray steps = sec.optJSONArray("steps");
        if (steps != null) {
            for (int i = 0; i < steps.length(); i++) {
                JSONObject st = steps.optJSONObject(i);
                if (st != null) {
                    stepsSb.append(' ').append(st.optString("title", "").toLowerCase(Locale.US))
                           .append(' ').append(st.optString("desc", "").toLowerCase(Locale.US));
                }
            }
        }
        String stepsLow = stepsSb.toString();

        if (!queryLow.isEmpty()) {
            if (titleLow.contains(queryLow)) score += 10.0;
            if (summaryLow.contains(queryLow)) score += 6.0;
            if (stepsLow.contains(queryLow)) score += 4.5;
        }
        for (String tok : tokens) {
            if (tok.length() < 2) continue;
            if (titleLow.contains(tok)) score += 3.5;
            if (summaryLow.contains(tok)) score += 2.2;
            if (stepsLow.contains(tok)) score += 1.6;
            if (tipLow.contains(tok)) score += 1.2;
        }
        return Math.round(score * 100.0) / 100.0;
    }

    private static class ScoredObj {
        double score;
        JSONObject obj;
        ScoredObj(double s, JSONObject o) { this.score = s; this.obj = o; }
    }

    public JSONObject searchGuideJson(String query, String lang, boolean useAiApi) throws Exception {
        String code = normalizeLang(lang);
        JSONObject guide = getGuideContentJson(code);
        JSONObject ui = guide.optJSONObject("ui");
        if (ui == null) ui = new JSONObject();
        JSONArray sections = guide.optJSONArray("sections");
        if (sections == null) sections = new JSONArray();

        String qClean = query == null ? "" : query.trim();
        if (qClean.isEmpty()) {
            return new JSONObject()
                .put("ok", true)
                .put("query", "")
                .put("lang", code)
                .put("source", "offline_semantic")
                .put("answer", "")
                .put("matched_intents", new JSONArray())
                .put("results", sections)
                .put("quick_actions", new JSONArray())
                .put("suggested_queries", ui.optJSONArray("suggested_queries") != null ? ui.optJSONArray("suggested_queries") : new JSONArray());
        }

        String qLow = qClean.toLowerCase(Locale.US);
        List<String> tokens = tokenizeQuery(qClean);

        // 1. Score multilingual intents
        JSONArray intents = getBundle().optJSONArray("intents");
        List<ScoredObj> scoredIntents = new ArrayList<>();
        Map<String, Double> sectionBoosts = new HashMap<>();
        if (intents != null) {
            for (int i = 0; i < intents.length(); i++) {
                JSONObject it = intents.optJSONObject(i);
                if (it == null) continue;
                double sc = scoreIntent(qLow, tokens, it);
                if (sc > 0) {
                    scoredIntents.add(new ScoredObj(sc, it));
                    String sid = it.optString("section_id", "");
                    Double prev = sectionBoosts.get(sid);
                    if (prev == null || sc > prev) sectionBoosts.put(sid, sc);
                }
            }
        }
        Collections.sort(scoredIntents, new Comparator<ScoredObj>() {
            @Override
            public int compare(ScoredObj a, ScoredObj b) {
                return Double.compare(b.score, a.score);
            }
        });

        // 2. Score sections (local + bilingual EN/TH fallback)
        Map<String, JSONObject> enMap = buildSectionMap("en");
        Map<String, JSONObject> thMap = buildSectionMap("th");
        List<ScoredObj> scoredSections = new ArrayList<>();
        for (int i = 0; i < sections.length(); i++) {
            JSONObject sec = sections.optJSONObject(i);
            if (sec == null) continue;
            String sid = sec.optString("id", "");
            double boost = sectionBoosts.containsKey(sid) ? sectionBoosts.get(sid) : 0.0;
            double scLocal = scoreSection(qLow, tokens, sec, boost);
            double scEn = !"en".equals(code) ? (scoreSection(qLow, tokens, enMap.get(sid), 0.0) * 0.65) : 0.0;
            double scTh = !"th".equals(code) ? (scoreSection(qLow, tokens, thMap.get(sid), 0.0) * 0.65) : 0.0;
            double total = Math.round(Math.max(scLocal, Math.max(boost + scEn, boost + scTh)) * 100.0) / 100.0;
            if (total > 0) {
                JSONObject item = new JSONObject(sec.toString());
                item.put("score", total);
                scoredSections.add(new ScoredObj(total, item));
            }
        }
        Collections.sort(scoredSections, new Comparator<ScoredObj>() {
            @Override
            public int compare(ScoredObj a, ScoredObj b) {
                return Double.compare(b.score, a.score);
            }
        });

        JSONArray matchedResults = new JSONArray();
        for (ScoredObj so : scoredSections) matchedResults.put(so.obj);

        JSONObject topIntent = scoredIntents.isEmpty() ? null : scoredIntents.get(0).obj;

        // 3. Synthesize concise offline answer
        String offlineAnswer;
        if (topIntent != null) {
            JSONObject ansMap = topIntent.optJSONObject("answers");
            offlineAnswer = ansMap != null ? ansMap.optString(code, ansMap.optString("en", "")) : "";
        } else if (matchedResults.length() > 0) {
            JSONObject best = matchedResults.getJSONObject(0);
            JSONArray stArr = best.optJSONArray("steps");
            String firstDesc = (stArr != null && stArr.length() > 0 && stArr.optJSONObject(0) != null)
                ? stArr.optJSONObject(0).optString("desc", "")
                : "";
            offlineAnswer = (best.optString("title", "") + " — " + best.optString("summary", "") + " " + firstDesc).trim();
        } else {
            offlineAnswer = ui.optString("no_results", "ไม่พบหัวข้อที่ตรงกับคำค้นหา");
        }

        // 4. Quick deep-link actions
        JSONArray quickActions = new JSONArray();
        Set<String> seenTargets = new HashSet<>();
        if (topIntent != null) {
            String tv = topIntent.optString("target_view", "scan");
            String te = topIntent.optString("target_element", "");
            String lbl = findJumpLabelBySectionId(sections, topIntent.optString("section_id", ""), tv);
            quickActions.put(new JSONObject().put("label", lbl).put("target_view", tv).put("target_element", te));
            seenTargets.add(tv + "|" + te);
            String sv = topIntent.optString("secondary_view", "");
            if (!sv.isEmpty() && !seenTargets.contains(sv + "|")) {
                String sLbl = findJumpLabelByView(sections, sv);
                quickActions.put(new JSONObject().put("label", sLbl).put("target_view", sv).put("target_element", ""));
                seenTargets.add(sv + "|");
            }
        }
        int maxResActions = Math.min(2, matchedResults.length());
        for (int i = 0; i < maxResActions; i++) {
            JSONObject res = matchedResults.getJSONObject(i);
            String tv = res.optString("target_view", "");
            String te = res.optString("target_element", "");
            String key = tv + "|" + te;
            if (!tv.isEmpty() && !seenTargets.contains(key)) {
                quickActions.put(new JSONObject()
                    .put("label", res.optString("jump_label", tv))
                    .put("target_view", tv)
                    .put("target_element", te));
                seenTargets.add(key);
            }
        }

        // 5. Optional AI API enhancement if key is configured
        String finalAnswer = offlineAnswer;
        String source = "offline_semantic";
        if (useAiApi && (matchedResults.length() > 0 || topIntent != null)) {
            StringBuilder ctx = new StringBuilder(offlineAnswer);
            int ctxLimit = Math.min(2, matchedResults.length());
            for (int i = 0; i < ctxLimit; i++) {
                JSONObject r = matchedResults.getJSONObject(i);
                ctx.append("\n- ").append(r.optString("title")).append(": ").append(r.optString("summary"));
                JSONArray stArr = r.optJSONArray("steps");
                if (stArr != null) {
                    for (int j = 0; j < Math.min(3, stArr.length()); j++) {
                        JSONObject st = stArr.optJSONObject(j);
                        if (st != null) {
                            ctx.append("\n  * ").append(st.optString("title")).append(": ").append(st.optString("desc"));
                        }
                    }
                }
            }
            String aiTxt = tryExternalAiAnswer(qClean, code, ctx.toString());
            if (aiTxt != null && !aiTxt.isEmpty()) {
                finalAnswer = aiTxt;
                source = "ai_api";
            }
        }

        JSONArray matchedIntents = new JSONArray();
        for (int i = 0; i < Math.min(3, scoredIntents.size()); i++) {
            matchedIntents.put(scoredIntents.get(i).obj.optString("id", ""));
        }

        return new JSONObject()
            .put("ok", true)
            .put("query", qClean)
            .put("lang", code)
            .put("source", source)
            .put("answer", finalAnswer)
            .put("matched_intents", matchedIntents)
            .put("results", matchedResults)
            .put("quick_actions", quickActions)
            .put("suggested_queries", ui.optJSONArray("suggested_queries") != null ? ui.optJSONArray("suggested_queries") : new JSONArray());
    }

    private Map<String, JSONObject> buildSectionMap(String langCode) {
        Map<String, JSONObject> map = new HashMap<>();
        try {
            JSONObject pack = getGuideContentJson(langCode);
            JSONArray arr = pack.optJSONArray("sections");
            if (arr != null) {
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject s = arr.optJSONObject(i);
                    if (s != null) map.put(s.optString("id", ""), s);
                }
            }
        } catch (Exception ignored) {}
        return map;
    }

    private static String findJumpLabelBySectionId(JSONArray sections, String sid, String fallback) {
        for (int i = 0; i < sections.length(); i++) {
            JSONObject s = sections.optJSONObject(i);
            if (s != null && sid.equals(s.optString("id"))) {
                String lbl = s.optString("jump_label", "");
                if (!lbl.isEmpty()) return lbl;
            }
        }
        return fallback;
    }

    private static String findJumpLabelByView(JSONArray sections, String view) {
        for (int i = 0; i < sections.length(); i++) {
            JSONObject s = sections.optJSONObject(i);
            if (s != null && view.equals(s.optString("target_view"))) {
                String lbl = s.optString("jump_label", "");
                if (!lbl.isEmpty()) return lbl;
            }
        }
        return view;
    }

    private static String envOrEmpty(String key) {
        String v = System.getenv(key);
        return v == null ? "" : v.trim();
    }

    private static String tryExternalAiAnswer(String query, String lang, String contextSummary) {
        String geminiKey = envOrEmpty("PHOTOAI_GUIDE_GEMINI_API_KEY");
        if (geminiKey.isEmpty()) geminiKey = envOrEmpty("GEMINI_API_KEY");
        String openaiKey = envOrEmpty("PHOTOAI_GUIDE_OPENAI_API_KEY");
        if (openaiKey.isEmpty()) openaiKey = envOrEmpty("OPENAI_API_KEY");
        if (geminiKey.isEmpty() && openaiKey.isEmpty()) return null;

        String prompt = "You are the built-in help assistant for PhotoOrganizerAI. "
            + "Answer the user's question concisely in language '" + lang + "' (2-4 sentences, practical steps) "
            + "using ONLY the app facts below.\n\nApp Facts:\n" + contextSummary + "\n\nUser Question: " + query;

        if (!geminiKey.isEmpty()) {
            try {
                String model = envOrEmpty("PHOTOAI_GUIDE_GEMINI_MODEL");
                if (model.isEmpty()) model = "gemini-2.0-flash";
                String url = "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent?key=" + geminiKey;
                JSONObject payload = new JSONObject();
                payload.put("contents", new JSONArray().put(
                    new JSONObject().put("parts", new JSONArray().put(new JSONObject().put("text", prompt)))
                ));
                payload.put("generationConfig", new JSONObject().put("temperature", 0.2).put("maxOutputTokens", 240));
                String body = postJson(url, payload.toString(), null);
                if (body != null) {
                    JSONObject data = new JSONObject(body);
                    JSONArray cands = data.optJSONArray("candidates");
                    if (cands != null && cands.length() > 0) {
                        JSONObject content = cands.getJSONObject(0).optJSONObject("content");
                        JSONArray parts = content != null ? content.optJSONArray("parts") : null;
                        if (parts != null) {
                            StringBuilder sb = new StringBuilder();
                            for (int i = 0; i < parts.length(); i++) {
                                sb.append(parts.getJSONObject(i).optString("text", ""));
                            }
                            String txt = sb.toString().trim();
                            if (!txt.isEmpty()) return txt;
                        }
                    }
                }
            } catch (Exception ignored) {}
        }

        if (!openaiKey.isEmpty()) {
            try {
                String url = envOrEmpty("PHOTOAI_GUIDE_OPENAI_URL");
                if (url.isEmpty()) url = "https://api.openai.com/v1/chat/completions";
                String model = envOrEmpty("PHOTOAI_GUIDE_OPENAI_MODEL");
                if (model.isEmpty()) model = "gpt-4o-mini";
                JSONObject payload = new JSONObject();
                payload.put("model", model);
                payload.put("temperature", 0.2);
                payload.put("max_tokens", 240);
                payload.put("messages", new JSONArray()
                    .put(new JSONObject().put("role", "system").put("content", "You are PhotoOrganizerAI's concise help assistant."))
                    .put(new JSONObject().put("role", "user").put("content", prompt))
                );
                String body = postJson(url, payload.toString(), "Bearer " + openaiKey);
                if (body != null) {
                    JSONObject data = new JSONObject(body);
                    JSONArray choices = data.optJSONArray("choices");
                    if (choices != null && choices.length() > 0) {
                        JSONObject msg = choices.getJSONObject(0).optJSONObject("message");
                        String txt = msg != null ? msg.optString("content", "").trim() : "";
                        if (!txt.isEmpty()) return txt;
                    }
                }
            } catch (Exception ignored) {}
        }
        return null;
    }

    private static String postJson(String urlStr, String jsonBody, String authHeader) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(urlStr).openConnection();
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setConnectTimeout(5000);
        conn.setReadTimeout(6000);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        if (authHeader != null && !authHeader.isEmpty()) {
            conn.setRequestProperty("Authorization", authHeader);
        }
        try (OutputStream os = conn.getOutputStream()) {
            os.write(jsonBody.getBytes(StandardCharsets.UTF_8));
        }
        int code = conn.getResponseCode();
        if (code < 200 || code >= 300) {
            conn.disconnect();
            return null;
        }
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        try (InputStream is = conn.getInputStream()) {
            byte[] buf = new byte[4096];
            int n;
            while ((n = is.read(buf)) > 0) baos.write(buf, 0, n);
        } finally {
            conn.disconnect();
        }
        return baos.toString("UTF-8");
    }
}
