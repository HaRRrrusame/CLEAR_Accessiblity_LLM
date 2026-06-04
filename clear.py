import sys
import io
import csv
import json
import os
import re
import base64
import random
import xml.etree.ElementTree as ET
from collections import OrderedDict
from PIL import Image
from openai import OpenAI
from httpx import Client as HttpxClient

try:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# ==========================================
# 0. Configuration
# ==========================================
client = OpenAI(
    api_key="YOUR_API_KEY_HERE",
    http_client=HttpxClient(headers={"User-Agent": "MyAccessAgent/1.0"}),
)

FILE_CONFIG = {
    "report_txt": "data/Wish/03/report_Wish_2026-02-02-06_00_47.txt",
    "xml_dump": "data/Wish/03/window_dump.xml",
    "screenshot": "data/Wish/03/Screenshot_20260202_150006.png",
    "output_dir": "outputs/Wish/03",
    "legal_cases": "legal_cases.json",
}

TARGET_VIOLATIONS = ["Touch target", "Item label", "Text contrast"]

# ==========================================
# WCAG Requirement Lookup
# ==========================================
REQUIREMENTS = {
    "1.1.1": "All non-text content that is presented to the user has a text alternative that serves the equivalent purpose.",
    "1.4.3": "The visual presentation of text and images of text has a contrast ratio of at least 4.5:1.",
    "2.5.5": "The size of the target for pointer inputs is at least 44 by 44 CSS pixels.",
    "2.5.8": "The size of the target for pointer inputs is at least 24 by 24 CSS pixels.",
    "N/A": "Android Material Design guidelines recommend a minimum touch target size of 48x48dp."
}

# ==========================================
# 1. Persona Definitions
# ==========================================
PERSONAS = {
    "Touch target": [
        {
            "name": "Ichiro (35)",
            "location": "Japan",
            "condition": "Cerebral Palsy",
            "prevalence_per_100k": 200, 
            "constraints": "Involuntary movements causing touch deviations of approx. 40px.",
            "psychology": "Low frustration threshold regarding operational errors.",
            "logic": "Due to involuntary muscle spasms, touch interactions frequently land outside the defined boundaries.",
        },
        {
            "name": "Zhang (70)",
            "location": "Japan",
            "condition": "Parkinson's Disease",
            "prevalence_per_100k": 142, 
            "constraints": "Resting tremors; difficulty with fine motor control.",
            "psychology": "High anxiety when performing critical tasks.",
            "logic": "Hand tremors prevent accurate selection of small targets.",
        },
    ],
    "Text contrast": [
        {
            "name": "Hiroshi (72)",
            "location": "Japan",
            "condition": "Glaucoma",
            "prevalence_per_100k": 3097,
            "constraints": "Tunnel vision; reduced contrast sensitivity.",
            "psychology": "Strong anxiety about missing critical information.",
            "logic": "Low-contrast text blends into the background, making it invisible.",
        },
        {
            "name": "Keiko (65)",
            "location": "Japan",
            "condition": "Cataracts",
            "prevalence_per_100k": 1435,
            "constraints": "Cloudy vision; difficulty reading low-contrast text.",
            "psychology": "Prone to eye strain; finds prolonged use painful.",
            "logic": "Blurred vision prevents recognition of faint colored text.",
        },
    ],
    "Item label": [
        {
            "name": "Mika (62)",
            "location": "Japan",
            "condition": "Diabetic Retinopathy",
            "prevalence_per_100k": 210,  
            "constraints": "Uses large text and sometimes TalkBack; struggles to identify unlabeled icons.",
            "psychology": "Avoids exploring unknown controls due to fear of triggering unintended actions.",
            "logic": "Without an accessible label, the screen reader cannot convey the control's purpose.",
        },
        {
            "name": "Akira (28)",
            "location": "Japan",
            "condition": "Retinitis Pigmentosa",
            "prevalence_per_100k": 25, 
            "constraints": "Relies entirely on screen reader (VoiceOver/TalkBack).",
            "psychology": "Fear of buttons with unknown functions.",
            "logic": "Missing alternative text makes the function completely unintelligible.",
        },
    ],
}

# ==========================================
# 2. Helper Functions
# ==========================================
def extract_dp_from_text(issue_text):
    matches = re.findall(r'(\d+(?:\.\d+)?)\s*dp', issue_text.lower())
    sizes = [float(m) for m in matches if float(m) != 48.0]
    if sizes:
        return min(sizes)
    return 0.0

def select_persona_by_prevalence(violation_label):
    candidates = PERSONAS[violation_label]
    weights = [p["prevalence_per_100k"] for p in candidates]
    return random.choices(candidates, weights=weights, k=1)[0]

def load_legal_cases(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        print(f"Legal case DB loaded: {len(data)} violation type(s)")
        return data
    except FileNotFoundError:
        print(f"[WARNING] Legal case DB not found: {path} — continuing without legal cases")
        return {}
    except json.JSONDecodeError as e:
        print(f"[WARNING] Legal case DB JSON parse error: {e} — continuing without legal cases")
        return {}

def get_legal_case(legal_cases, violation_label):
    return legal_cases.get(violation_label, None)

def format_legal_case_for_prompt(case):
    return (
        f"Statute Name: {case.get('statute_name', '')}\n"
        f"Content and Requirements: {case.get('content', '')}\n"
        f"Penalties and Exposure: {case.get('penalties', '')}"
    )

def parse_bounds_string(text):
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", text.strip())
    if not match:
        return None
    return [
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        int(match.group(4)),
    ]

def is_resource_id(text):
    return re.fullmatch(r"[a-zA-Z0-9_.]+:[a-zA-Z0-9_/]+", text.strip()) is not None

def get_bounds_from_xml_by_id(xml_path, resource_id, occurrence_index=1):
    try:
        tree = ET.parse(xml_path)
        current_index = 0
        for node in tree.iter():
            if node.get("resource-id") == resource_id:
                current_index += 1
                if current_index != occurrence_index:
                    continue
                bounds_str = node.get("bounds")
                bounds = parse_bounds_string(bounds_str or "")
                if bounds:
                    return bounds, bounds_str
                return None, bounds_str
    except Exception as e:
        print(f"XML Search Error: {e}")
    return None, None

def get_xml_snippet(xml_path, lookup_key, key_type="bounds", occurrence_index=1):
    try:
        tree = ET.parse(xml_path)
        current_index = 0
        for node in tree.iter():
            if key_type == "bounds" and node.get("bounds") == lookup_key:
                return slim_xml_snippet(ET.tostring(node, encoding="unicode"))
            elif key_type == "id" and node.get("resource-id") == lookup_key:
                current_index += 1
                if current_index == occurrence_index:
                    return slim_xml_snippet(ET.tostring(node, encoding="unicode"))
    except Exception:
        return "XML Context Unavailable"
    return "Node Not Found"

_SLIM_KEEP_ATTRS = frozenset({
    "text", "content-desc", "resource-id", "class",
    "bounds", "clickable", "enabled", "focusable",
})

def slim_xml_snippet(xml_string):
    try:
        root = ET.fromstring(xml_string)
        for node in root.iter():
            for attr in list(node.attrib.keys()):
                if attr not in _SLIM_KEEP_ATTRS:
                    del node.attrib[attr]
        return ET.tostring(root, encoding="unicode")
    except ET.ParseError:
        return xml_string

def encode_image(image_path):
    if not os.path.exists(image_path):
        return None
    with open(image_path, "rb") as image_file:
        return base64.b64encode(image_file.read()).decode("utf-8")

def crop_violation_area(img_path, bounds, output_path):
    try:
        img = Image.open(img_path)
        x1, y1, x2, y2 = bounds
        w, h = (x2 - x1), (y2 - y1)

        padding_w = int(w * 0.2)
        padding_h = int(h * 0.2)

        crop_box = (
            int(max(0, x1 - padding_w)),
            int(max(0, y1 - padding_h)),
            int(min(img.width, x2 + padding_w)),
            int(min(img.height, y2 + padding_h)),
        )

        img.crop(crop_box).save(output_path)
        return True
    except Exception as e:
        print(f"Crop Error: {e}")
        return False

def format_bounds(bounds):
    return f"[{bounds[0]}, {bounds[1]}, {bounds[2]}, {bounds[3]}]"

def resolve_task_bounds(task, xml_path):
    if task["type"] == "bounds":
        return task["bounds"]
    occurrence_index = task.get("id_occurrence_index", 1)
    found_bounds, _ = get_bounds_from_xml_by_id(
        xml_path,
        task["raw_key"],
        occurrence_index=occurrence_index,
    )
    if found_bounds is None:
        print(
            f"[WARNING] bounds unresolvable: id={task['raw_key']} "
            f"occurrence={occurrence_index} "
        )
    return found_bounds

def parse_violation_tasks(report_text):
    normalized_text = report_text.replace("\r\n", "\n").strip()
    blocks = re.split(r"\n\s*\n+", normalized_text)
    tasks = []
    id_occurrence_counter = {}

    for block in blocks:
        block = block.strip()
        if not block:
            continue
        lines = [line.rstrip() for line in block.split("\n")]
        if len(lines) < 2:
            continue
        label = lines[0].strip()
        raw_key = lines[1].strip()
        desc = "\n".join(lines[2:]).strip()
        bounds = parse_bounds_string(raw_key)
        if bounds is not None:
            tasks.append({
                "label": label,
                "bounds": bounds,
                "raw_key": raw_key,
                "desc": desc,
                "type": "bounds",
                "id_occurrence_index": None,
            })
            continue

        if is_resource_id(raw_key):
            composite_key = (label, raw_key)
            id_occurrence_counter[composite_key] = id_occurrence_counter.get(composite_key, 0) + 1
            tasks.append({
                "label": label,
                "bounds": None,
                "raw_key": raw_key,
                "desc": desc,
                "type": "id",
                "id_occurrence_index": id_occurrence_counter[composite_key],
            })
    return tasks

def group_tasks_by_violation(tasks, xml_path):
    grouped = OrderedDict()
    for task in tasks:
        label = task["label"]
        if label not in TARGET_VIOLATIONS:
            continue

        task_with_bounds = dict(task)
        task_with_bounds["final_bounds"] = resolve_task_bounds(task, xml_path)

        if label not in grouped:
            grouped[label] = {
                "label": label,
                "representative_task": None,
                "tasks": [],
                "all_grouped_bounds": [],
                "unresolved_ids": [],
            }

        grouped[label]["tasks"].append(task_with_bounds)

        if task_with_bounds["final_bounds"] is not None:
            grouped[label]["all_grouped_bounds"].append(task_with_bounds["final_bounds"])
            if grouped[label]["representative_task"] is None:
                grouped[label]["representative_task"] = task_with_bounds
        else:
            grouped[label]["unresolved_ids"].append(task_with_bounds["raw_key"])

    return grouped

# ==========================================
# 3. Main Pipeline
# ==========================================
def run_ally_humanizer():
    os.makedirs(FILE_CONFIG["output_dir"], exist_ok=True)

    few_shot_example = """### Output Style Example
    [1. Physical Barrier]
    The target element is an interactive view with no text or content description, making it unreadable by screen readers. Akira, who relies entirely on screen readers, cannot perceive any information about this element, rendering it invisible to him. This physical barrier applies equally to the other 0 grouped instances on this screen.

    [2. Functional Blockage]
    On the smart home dashboard screen, Zhang is attempting to select the "Thermostat" button to adjust the room temperature. Due to his hand tremors and the small touch target, his tap frequently lands outside the intended area, causing the adjacent "Security Camera" button to be activated. As a result, he cannot reliably access the temperature controls.

    [3. Legal/Compliance Concerns (Critical/High Risk)]
    The functional failure described in stage 2 violates WCAG 2.1 SC 1.1.1 (Level A), "failing to meet even the minimum baseline requirement for accessibility." Under Japan's Act on the Elimination of Discrimination against Persons with Disabilities, creating accessible environments is an obligation to make efforts, and ignoring this violation may prevent the prompt fulfillment of the legal duty to provide "reasonable accommodation" when requested, potentially escalating into legal risks and disputes. Internationally, because the European Accessibility Act mandates compliance with accessibility standards, this WCAG failure is legally actionable and carries severe penalties like a fine not exceeding €60,000 or imprisonment for a term not exceeding 18 months, or both.
    """

    legal_cases = load_legal_cases(FILE_CONFIG["legal_cases"])

    with open(FILE_CONFIG["report_txt"], "r", encoding="utf-8") as f:
        content = f.read()

    tasks = parse_violation_tasks(content)
    grouped_tasks = group_tasks_by_violation(tasks, FILE_CONFIG["xml_dump"])

    print("\n--- Violation Detection Summary ---")
    detected_counts = {v: 0 for v in TARGET_VIOLATIONS}
    for task in tasks:
        if task["label"] in detected_counts:
            detected_counts[task["label"]] += 1
    for v, c in detected_counts.items():
        print(f"[{v}]: {c} instance(s)")
    print(f"Total: {sum(detected_counts.values())} target violation(s) detected.")
    print(f"Reports to process after grouping: {len(grouped_tasks)}")
    print("-----------------------------------\n")

    file_counter = 1
    summary_data = []

    # System prompt for evidence-only (no persona) report
    SYSTEM_PROMPT_NOPERSONA = "You are an accessibility analyst. Write a concise summary in plain English."

    # System prompt for persona-based narrative report
    SYSTEM_PROMPT = (
        "You are an accessibility analyst. "
        "Use ONLY the provided 'Normative Success Criterion Evidence' as the authoritative requirement text. "
        "Do NOT introduce other standards, exceptions, or additional rules. "
        "Write in English. "
        "Do NOT use any Markdown formatting (no ###, **, *, or bullet points). Write in plain text only. "
        "However, you MUST keep the plain text stage labels exactly as requested (e.g., '1. Physical Barrier:', '2. Functional Blockage:', '3. Legal/Compliance Concerns:'). "
        "CRITICAL STYLE RULES: "
        "(1) Do NOT end any section with a general concluding sentence that summarizes the overall impact or restates the theme. Each section must end at the last specific, concrete observation — not a wrap-up. "
        "(2) Avoid phrases such as 'thereby diminishing', 'overall user experience', 'motivation to continue using the app', 'highlighting the importance of', 'highlighting the legal obligation', 'underscoring the need for', or any sentence that begins with 'This highlights' / 'This underscores' / 'This demonstrates'. "
        "(3) Write as a factual analyst recording observations, not as a persuasive narrator drawing lessons."
    )

    for v_label, group in grouped_tasks.items():
        representative_task = group["representative_task"]

        if representative_task is None:
            print(f"Skip group (all instance bounds unresolvable): {v_label}")
            continue

        representative_bounds = representative_task["final_bounds"]

        if representative_bounds is None:
            print(f"Skip group (representative bounds not found): {v_label}")
            continue

        grouped_bounds = group["all_grouped_bounds"]
        grouped_bounds_str_list = [format_bounds(b) for b in grouped_bounds]
        grouped_bounds_str_list += [f"[ID:{rid}]" for rid in group["unresolved_ids"]]
        grouped_bounds_str = "; ".join(grouped_bounds_str_list) if grouped_bounds_str_list else "[]"
        grouped_instance_count = len(group["tasks"])

        # ==========================================
        # Dynamic Risk Level and SC Resolution
        # ==========================================
        if v_label == "Item label":
            sc_id, level, risk = "1.1.1", "A", "Critical"
            title = "Non-text Content"
        elif v_label == "Text contrast":
            sc_id, level, risk = "1.4.3", "AA", "High"
            title = "Contrast (Minimum)"
        elif v_label == "Touch target":
            size_dp = extract_dp_from_text(representative_task['desc'])
            if size_dp < 24.0:
                sc_id, level, risk = "2.5.8", "AA", "High"
                title = "Target Size (Minimum)"
            elif 24.0 <= size_dp < 44.0:
                sc_id, level, risk = "2.5.5", "AAA", "Medium"
                title = "Target Size (Enhanced)"
            else:
                sc_id, level, risk = "N/A", "Platform", "Low"
                title = "Platform Guidelines"
        else:
            sc_id, level, risk = "N/A", "N/A", "Unknown"
            title = "Unknown"

        requirement = REQUIREMENTS.get(sc_id, "Requirement not found.")

        # Persona and legal case selection
        persona = select_persona_by_prevalence(v_label)
        legal_case = get_legal_case(legal_cases, v_label)
        legal_case_text = (
            format_legal_case_for_prompt(legal_case)
            if legal_case
            else "No case available for this violation type."
        )
        has_legal_case = legal_case is not None

        # ==========================================
        # Dynamic Layer 3 Prompt Generation
        # ==========================================
        if risk == "Critical" or risk == "High":
            if risk == "Critical":
                level_context = "failing to meet even the minimum baseline requirement for accessibility."
            else:
                level_context = "failing to meet the globally recognized standard for legal compliance."
                
            layer3_prompt = f"""3. Legal/Compliance Concerns (Japan and International):
   Write EXACTLY 3 sentences in a single paragraph. Do NOT write a 4th sentence. Do NOT use steps or labels (except the main header).
   
   You MUST strictly follow the exact causal logic and phrasing template shown in the "[3. Legal/Compliance Concerns (Critical/High Risk)]" section of the Output Style Reference above. 

   Sentence 1 (Technical Standard Violation): Explicitly state that the functional failure described in stage 2 violates WCAG 2.1 SC {sc_id} (Level {level}), "{level_context}"

   Sentence 2 (Domestic Legal Risk): State that under Japan's Act on the Elimination of Discrimination against Persons with Disabilities, creating accessible environments is an obligation to make efforts, and ignoring this violation may prevent the prompt fulfillment of the legal duty to provide "reasonable accommodation" when requested, escalating into legal risks and disputes.

   Sentence 3 (Foreign Statute and Penalties): Start EXACTLY with "Internationally, ". Explain that because the [Foreign Statute] mandates compliance with accessibility standards, this WCAG failure is legally actionable and carries severe penalties like [exact penalties]. Stop immediately after stating penalties."""

            nopersona_layer3 = f"""3. Legal/Compliance Concerns (Japan and International):
   - STRICT RULE: You MUST strictly follow the exact causal logic and phrasing template shown in the "[3. Legal/Compliance Concerns (Critical/High Risk)]" section of the Output Style Reference.
   - Explicitly state that the failure violates WCAG 2.1 SC {sc_id} (Level {level}), "{level_context}"
   - State that under Japan's Act, creating accessible environments is an obligation to make efforts, and ignoring this may prevent the prompt fulfillment of the legal duty to provide "reasonable accommodation" when requested, escalating into legal risks.
   - Start EXACTLY with "Internationally, ". Explain that because the [Foreign Statute] mandates compliance with accessibility standards, this WCAG failure is legally actionable and carries severe penalties like [exact penalties]. Stop immediately after stating penalties."""

        elif risk == "Medium":
            level_context = "falling short of the recommended best practices for accessibility."
            layer3_prompt = f"""3. Legal/Compliance Concerns (Potential Litigation Risk):
   Write EXACTLY 3 sentences in a single paragraph. Do NOT write a 4th sentence. Do NOT use steps or labels (except the main header).

   Sentence 1 (Technical Standard Violation): Explicitly state that the functional failure described in stage 2 violates WCAG 2.1 SC {sc_id} (Level {level}), "{level_context}"

   Sentence 2 (Domestic Legal Risk): Explain that while not a direct violation, ignoring this enhanced standard contradicts the proactive environmental improvement expected under Japan's Act, making it harder to fulfill the legal duty of providing "reasonable accommodation" when requested.

   Sentence 3 (Foreign Statute and Penalties): Start EXACTLY with "Internationally, ". Explain that accessibility lawsuits increasingly target elements failing to meet recommended best practices, creating an ongoing legal vulnerability even if basic compliance is met. (Do NOT mention specific fine amounts)."""

            nopersona_layer3 = f"""3. Legal/Compliance Concerns (Potential Litigation Risk):
   - Explicitly state that the functional failure violates WCAG 2.1 SC {sc_id} (Level {level}), "{level_context}"
   - Explain that while not a direct violation, ignoring this enhanced standard contradicts the proactive environmental improvement expected under Japan's Act, making it harder to fulfill the legal duty of providing "reasonable accommodation" when requested.
   - Start EXACTLY with "Internationally, ". Explain that accessibility lawsuits increasingly target elements failing to meet recommended best practices, creating an ongoing legal vulnerability. Do NOT mention specific fine amounts."""

        elif risk == "Low":
            layer3_prompt = f"""3. UX and Platform Guideline Concerns (Non-Legal):
   Write EXACTLY 3 sentences in a single paragraph. Do NOT write a 4th sentence. Do NOT mention laws, ADA, EAA, or legal penalties. Do NOT use steps or labels (except the main header).

   Sentence 1 (Platform Standard Violation): Explicitly state that while the element successfully meets the strictest WCAG 2.1 Level AAA requirements (44x44 CSS pixels), it "fails to meet Android's Material Design accessibility guidelines, which recommend a minimum touch target size of 48x48dp."

   Sentence 2 (Functional Consequence): Explain that this platform-specific usability issue can lead to frequent mis-taps and user frustration for individuals with motor impairments.

   Sentence 3 (Business Risk): State that ignoring platform-specific guidelines poses a business risk, potentially resulting in negative app reviews and decreased user engagement."""

            nopersona_layer3 = f"""3. UX and Platform Guideline Concerns (Non-Legal):
   - Explicitly state that while the element successfully meets the strictest WCAG 2.1 Level AAA requirements (44x44 CSS pixels), it "fails to meet Android's Material Design accessibility guidelines, which recommend a minimum touch target size of 48x48dp."
   - Explain that this platform-specific usability issue can lead to frequent mis-taps and user frustration.
   - State that ignoring platform-specific guidelines poses a business risk, potentially resulting in negative app reviews and decreased user engagement.
   - Do NOT mention laws, ADA, EAA, or legal penalties."""


        # International legal citation control (omit for Medium/Low risk)
        if has_legal_case and risk in ["Critical", "High"]:
            legal_instruction = f"""
### International Legal Statute & Penalties (MANDATORY CITATION)
You MUST explicitly cite the following foreign statute and its specific penalties in your Legal/Compliance Concerns section.
Include the statute name and exact severe penalties (e.g., specific fine amounts, imprisonment).

{legal_case_text}
"""
        else:
            legal_instruction = ""

        safe_label = v_label.replace(" ", "-")
        safe_persona_name = persona["name"].split(" ")[0]
        x_coord, y_coord = representative_bounds[0], representative_bounds[1]

        crop_filename = f"{file_counter:02d}_{safe_label}_group_crop_{x_coord}_{y_coord}.png"
        crop_path = os.path.join(FILE_CONFIG["output_dir"], crop_filename)

        json_filename = f"{file_counter:02d}_{safe_label}_{x_coord}_{y_coord}_GROUP.txt"
        json_path = os.path.join(FILE_CONFIG["output_dir"], json_filename)

        narrative_filename = (
            f"{file_counter:02d}_{safe_label}_group_narrative_{x_coord}_{y_coord}_{safe_persona_name}.txt"
        )
        narrative_path = os.path.join(FILE_CONFIG["output_dir"], narrative_filename)

        # Save metadata file
        try:
            with open(json_path, "w", encoding="utf-8") as jf:
                jf.write(f"Violation Type: {v_label}\n")
                jf.write(f"SC: {sc_id} {title} (Level {level}) - Risk: {risk}\n")
                jf.write(f"Representative Instance Bounds: {format_bounds(representative_bounds)}\n")
                jf.write(f"Number of Grouped Instances: {grouped_instance_count}\n")
                jf.write(f"All Grouped Bounds: {grouped_bounds_str}\n")
                jf.write(f"Unresolved Grouped Instances: {len(group['unresolved_ids'])}\n")
                jf.write(f"Representative Key/Raw: {representative_task['raw_key']}\n")
                if representative_task["type"] == "id":
                    jf.write(
                        "Representative ID Occurrence in Log: "
                        f"{representative_task.get('id_occurrence_index', 1)}\n"
                    )
                jf.write(f"Requirement: {requirement}\n")
                # Omit legal statute for Medium/Low risk
                if has_legal_case and risk in ["Critical", "High"]:
                    jf.write(f"Legal Statute: {legal_case.get('statute_name', '')}\n")
                jf.write(f"Description:\n{representative_task['desc']}\n")
        except Exception as e:
            print(f"Error saving group JSON file: {e}")

        # Crop screenshot around violation region
        if not crop_violation_area(FILE_CONFIG["screenshot"], representative_bounds, crop_path):
            print(f"Skip group (crop failed): {v_label} bounds={representative_bounds}")
            continue

        xml_lookup_key = representative_task["raw_key"]
        xml_snippet = get_xml_snippet(
            FILE_CONFIG["xml_dump"],
            xml_lookup_key,
            "id" if representative_task["type"] == "id" else "bounds",
            occurrence_index=representative_task.get("id_occurrence_index", 1) or 1,
        )
        base64_image = encode_image(crop_path)
        if not base64_image:
            print(f"Skip group (image encode failed): {crop_path}")
            continue

        # === GPT Request (persona-based narrative) ===
        persona_prompt = f"""
### Output Requirement (STRICT)
You MUST start your response with these lines exactly:
Violation Type: {v_label}
Representative Instance Bounds: {format_bounds(representative_bounds)}
Number of Grouped Instances: {grouped_instance_count}
All Grouped Bounds: {grouped_bounds_str}
SC: {sc_id} {title} (Level {level})

### Normative Success Criterion Evidence
WCAG 2.1 SC {sc_id} {title} (Level {level})
Requirement: {requirement}

### Input Data
- Representative Tool Description: {representative_task['desc']}
- UI Structure (XML snippet): {xml_snippet}
- Representative Key/Raw: {representative_task['raw_key']}
- Representative ID Occurrence in Log: {representative_task.get('id_occurrence_index', 'N/A')}
- Unresolved Grouped Instances: {len(group['unresolved_ids'])}

### Group Context
This violation is a representative instance of a group of same-type accessibility issues detected on the same screen.
Generate the narrative based on this representative instance, but frame the explanation as a problem that can also affect other grouped instances of the same violation type on the screen.

### Target Persona: {persona['name']}
- Location: {persona['location']}
- Condition: {persona['condition']}
- Constraints: {persona['constraints']}
- Psychology: {persona['psychology']}
{legal_instruction}

{few_shot_example}

### Task (3-Layer Causal Inference)
Generate a narrative in English following these 3 stages.
You MUST strictly follow the exact causal logic and phrasing template shown in the Output Style Reference above. 

1. Physical Barrier:
   Write EXACTLY 3 sentences in a single paragraph. Do NOT write a 4th sentence. Do NOT describe the functional consequence or task failure here (save that for stage 2).

   Sentence 1 (UI State): Using the XML structure, the screenshot, AND the Representative Tool Description (Accessibility Scanner report), describe the precise physical or structural state of the specific target element (e.g., its measured size in dp, exact contrast ratio, or missing text attribute).  State the facts directly starting with the element itself (e.g., "The target image preview lacks a content description...", "The 'Accounts' tab has a height of 32dp...").

   Sentence 2 (Physical Interaction Simulation): Describe EXACTLY how {persona['name']}'s physical constraints ({persona['constraints']}) physically or perceptually conflict with the element's state described in Sentence 1. (e.g., tap lands outside the box, text blends entirely into the background, screen reader announces nothing). 

   Sentence 3 (Group Application): State that this precise physical or perceptual barrier applies to the other {grouped_instance_count - 1} grouped instance(s) of this violation type on the screen. (e.g., "This physical barrier applies equally to the other X grouped instances on this screen.")

2. Functional Blockage:
   Write EXACTLY 3 sentences in a single paragraph. Do NOT write a 4th sentence. Do NOT use steps or labels.

   Sentence 1 (Grounded Intent): Using BOTH the XML structure and screenshot, define exactly what phase of the task {persona['name']} is in, and what specific element they are attempting to operate or recognize to achieve their goal. (e.g., "On the checkout screen, [Name] is attempting to select the 'Next' button to finalize the purchase.") Write a definite, evidence-based statement.

   Sentence 2 (Causal Chain of Error): Describe how the conflict between {persona['name']}'s constraints and the specific UI defect explicitly leads to an unintended system state or operational failure (e.g., activating the wrong element, missing a critical label). You MUST state this deterministically. 

   Sentence 3 (Service-Level Failure): In ONE single sentence, State the immediate task failure as a concrete, specific outcome. Do NOT add any concluding summary sentence after this. 

{layer3_prompt}
"""
        print(f"\n{'='*60}")
        print(f"[PROMPT: persona] No.{file_counter:02d} | {v_label} (Risk: {risk}) | {persona['name']}")
        print(f"{'='*60}")
        print(persona_prompt)
        print(f"{'='*60}\n")

        try:
            response = client.chat.completions.create(
                model="gpt-4o",
                messages=[
                    {
                        "role": "system",
                        "content": SYSTEM_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": persona_prompt,
                            },
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{base64_image}"},
                            },
                        ],
                    },
                ],
                temperature=0.1,
            )

            with open(narrative_path, "w", encoding="utf-8") as f:
                f.write(response.choices[0].message.content)

            print(
                f"Generated [persona][{file_counter:02d}] {v_label} "
                f"for {persona['name']} "
                f"(rep occurrence={representative_task.get('id_occurrence_index', 'N/A')}) "
                f"legal={'yes: ' + legal_case.get('statute_name', '') if has_legal_case and risk in ['Critical', 'High'] else 'none'}"
            )

            summary_data.append(
                [
                    file_counter,
                    "persona",
                    v_label,
                    sc_id,
                    format_bounds(representative_bounds),
                    grouped_instance_count,
                    grouped_bounds_str,
                    len(group["unresolved_ids"]),
                    representative_task["raw_key"],
                    representative_task.get("id_occurrence_index", ""),
                    persona["name"],
                    legal_case.get("statute_name", "") if has_legal_case and risk in ["Critical", "High"] else "",
                    narrative_filename,
                    json_filename,
                    crop_filename,
                ]
            )

            file_counter += 1

        except Exception as e:
            print(
                "API Error (persona): "
                f"{e} | v={v_label} sc={sc_id} bounds={representative_bounds} "
                f"persona={persona['name']} occurrence={representative_task.get('id_occurrence_index', 'N/A')}"
            )

        # === GPT Request (evidence-only summary) ===
        nopersona_filename = (
            f"{file_counter:02d}_{safe_label}_nopersona_summary_{x_coord}_{y_coord}.txt"
        )
        nopersona_path = os.path.join(FILE_CONFIG["output_dir"], nopersona_filename)

        nopersona_prompt = f"""
Scanner Report: {representative_task['desc']}
XML Snippet: {xml_snippet}
Screenshot: [attached image]

Summarize this accessibility violation in English based on the inputs above.
"""
        print(f"\n{'='*60}")
        print(f"[PROMPT: nopersona] No.{file_counter:02d} | {v_label} (Risk: {risk})")
        print(f"{'='*60}")
        print(nopersona_prompt)
        print(f"{'='*60}\n")

        try:
            response_nopersona = client.chat.completions.create(
                model="gpt-4o",
                messages=[
                    {
                        "role": "system",
                        "content": SYSTEM_PROMPT_NOPERSONA,
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": nopersona_prompt,
                            },
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{base64_image}"},
                            },
                        ],
                    },
                ],
                temperature=0.1,
            )

            with open(nopersona_path, "w", encoding="utf-8") as f:
                f.write(response_nopersona.choices[0].message.content)

            print(
                f"Generated [nopersona][{file_counter:02d}] {v_label} "
                f"(rep occurrence={representative_task.get('id_occurrence_index', 'N/A')}) "
                f"[inputs: scanner report + screenshot + XML only]"
            )

            summary_data.append(
                [
                    file_counter,
                    "nopersona",
                    v_label,
                    sc_id,
                    format_bounds(representative_bounds),
                    grouped_instance_count,
                    grouped_bounds_str,
                    len(group["unresolved_ids"]),
                    representative_task["raw_key"],
                    representative_task.get("id_occurrence_index", ""),
                    "",  # Persona (none)
                    "",  # LegalCase (none — nopersona uses no legal references)
                    nopersona_filename,
                    json_filename,
                    crop_filename,
                ]
            )

            file_counter += 1

        except Exception as e:
            print(
                "API Error (nopersona): "
                f"{e} | v={v_label} sc={sc_id} bounds={representative_bounds} "
                f"occurrence={representative_task.get('id_occurrence_index', 'N/A')}"
            )

    # === Save summary CSV ===
    csv_path = os.path.join(FILE_CONFIG["output_dir"], "00_summary.csv")
    try:
        with open(csv_path, "w", encoding="utf-8", newline="") as csvfile:
            writer = csv.writer(csvfile)
            writer.writerow(
                [
                    "No",
                    "Mode",
                    "ErrorType",
                    "SC",
                    "RepresentativeBounds",
                    "GroupedInstanceCount",
                    "AllGroupedBounds",
                    "UnresolvedGroupedInstances",
                    "RepresentativeKey",
                    "RepresentativeIdOccurrenceInLog",
                    "Persona",
                    "LegalCase",
                    "OutputFile",
                    "JSONFile",
                    "ImageFile",
                ]
            )
            writer.writerows(summary_data)
        print(f"\nSummary CSV saved: {csv_path}")
    except Exception as e:
        print(f"Error saving summary CSV: {e}")


if __name__ == "__main__":
    run_ally_humanizer()