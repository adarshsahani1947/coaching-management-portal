/* ============================================================================
   Full-App Hindi UI Translator (`js/core/i18n_hi.js`)
   - Activates automatically when `<html lang="hi">`.
   - Translates navigation, dashboards, dossiers, student/faculty forms,
     address cascades, gender/batch/class labels, modals, approvals, fees,
     attendance, exam/seating console, guest portal, Study Assistant,
     `<option>` display text (preserving canonical `.value`), `document.title`,
     placeholders, tooltips, aria-labels, and `data-confirm` dialogs.
   - Preserves leading emojis, trailing counts, proper personal names, IDs,
     codes, URLs, and emails.
   - Skips `<script>`, `<style>`, `<code>`, `<pre>`, `<textarea>`,
     `[data-no-translate]`, and `.cbt-runner` (native bilingual EN/HI data).
   ============================================================================ */
(function () {
  'use strict';

  if ((document.documentElement.getAttribute('lang') || 'en').toLowerCase() !== 'hi') {
    return;
  }

  var DICT = {
    // ── Topbar & Navigation ────────────────────────────────────────────────
    'Dashboard': 'डैशबोर्ड',
    'Admin Dashboard': 'प्रशासक डैशबोर्ड',
    'Teacher Dashboard': 'शिक्षक डैशबोर्ड',
    'Student Dashboard': 'छात्र डैशबोर्ड',
    'Developer Dashboard': 'डेवलपर डैशबोर्ड',
    'Overview': 'अवलोकन',
    'Notices': 'सूचनाएँ',
    'Announcements': 'घोषणाएँ',
    'Latest Announcements': 'नवीनतम घोषणाएँ',
    'People': 'लोग',
    'Student Hub': 'छात्र केंद्र',
    'Students': 'छात्र',
    'Students Directory': 'छात्र निर्देशिका',
    'Enroll Student': 'नया छात्र जोड़ें',
    'Enroll New Student': 'नया छात्र नामांकन',
    'Edit Student Profile': 'छात्र प्रोफ़ाइल संपादित करें',
    'Student Dossier': 'छात्र डोज़ियर',
    'Dossier': 'डोज़ियर',
    'Approvals': 'स्वीकृतियाँ',
    'Faculty': 'शिक्षक / संकाय',
    'Faculty / Teacher': 'शिक्षक / संकाय',
    'Teachers': 'शिक्षक',
    'Batch ID Cards': 'बैच आईडी कार्ड',
    'ID Card': 'आईडी कार्ड',
    'Print ID Card': 'आईडी कार्ड प्रिंट करें',
    'Operations': 'संचालन',
    'Attendance': 'उपस्थिति',
    'Faculty Attendance': 'शिक्षक उपस्थिति',
    'Staff Payouts': 'शिक्षक भुगतान',
    'Fees & Receipts': 'शुल्क एवं रसीदें',
    'Fees': 'शुल्क',
    'Transport': 'परिवहन',
    'Bus Routes': 'बस रूट',
    'Academics': 'अकादमिक',
    'Exams': 'परीक्षाएँ',
    'Exam': 'परीक्षा',
    'Exam Management': 'परीक्षा प्रबंधन',
    'Exam Management & Seating Console': 'परीक्षा प्रबंधन एवं बैठक व्यवस्था कंसोल',
    'Admit Cards': 'प्रवेश पत्र',
    'Online CBT': 'ऑनलाइन CBT',
    'Mock Tests': 'मॉक टेस्ट',
    'Mock Test Center': 'मॉक टेस्ट केंद्र',
    'Question Bank': 'प्रश्न बैंक',
    'Promotion': 'पदोन्नति',
    'System': 'सिस्टम',
    'Modules': 'मॉड्यूल',
    'Appearance': 'थीम व रूप',
    'Activity Log': 'गतिविधि लॉग',
    'Audit Log': 'ऑडिट लॉग',
    'Backup': 'बैकअप',
    'Download ZIP': 'ZIP डाउनलोड करें',
    'Quick Backup': 'त्वरित बैकअप',
    'Download a verified archive of portal records & config.': 'पोर्टल रिकॉर्ड व सेटिंग्स का सत्यापित बैकअप डाउनलोड करें।',
    'Profile': 'प्रोफ़ाइल',
    'My Profile': 'मेरी प्रोफ़ाइल',
    'Settings': 'सेटिंग्स',
    'Console': 'कंसोल',
    'Logs': 'लॉग्स',
    'Logout': 'लॉग आउट',
    'Sign Out': 'साइन आउट',
    'About Institute': 'संस्थान के बारे में',
    'Guest Exam': 'अतिथि परीक्षा',
    'Guest Examination Portal': 'अतिथि परीक्षा पोर्टल',
    'Enter Exam Portal →': 'परीक्षा पोर्टल में जाएँ →',
    'Privacy Policy': 'गोपनीयता नीति',
    'Privacy': 'गोपनीयता',
    'Terms of Service': 'सेवा की शर्तें',
    'Terms': 'शर्तें',
    'Account Deletion': 'खाता हटाना',
    'Developer Console': 'डेवलपर कंसोल',
    'Study Assistant': 'अध्ययन सहायक',
    'Toggle Dark Mode': 'डार्क मोड बदलें',
    'Search menu... (Ctrl+K)': 'मेनू खोजें... (Ctrl+K)',
    'Browse Mock Tests': 'मॉक टेस्ट देखें',
    'New Student Admission': 'नया छात्र प्रवेश',
    'Faculty Registration': 'शिक्षक पंजीकरण',
    'Admin': 'प्रशासक',
    'Administrator': 'प्रशासक',
    'Student': 'छात्र',
    'Teacher': 'शिक्षक',
    'Developer': 'डेवलपर',
    'Workspace': 'कार्यक्षेत्र',
    'Account Role': 'खाता भूमिका',
    'Coaching Centre': 'कोचिंग केंद्र',
    'Create Coaching Centre': 'कोचिंग केंद्र बनाएँ',
    'Add Branch': 'शाखा जोड़ें',
    'Student Documents': 'छात्र डॉक्यूमेंट्स',
    'Student Uploaded Documents & Photos': 'छात्र अपलोड किए गए डॉक्यूमेंट्स व फ़ोटो',
    'Setup Wizard': 'सेटअप विज़ार्ड (Setup Wizard)',
    'Control Center': 'कंट्रोल सेंटर',
    'Error Reports': 'त्रुटि रिपोर्ट्स (Error Reports)',
    'Online CBT Tests': 'ऑनलाइन CBT टेस्ट',
    'Online CBT Practice': 'ऑनलाइन CBT प्रैक्टिस',
    'Online Admissions': 'ऑनलाइन एडमिशन',
    'Instant QR / Token Verifier': 'त्वरित QR / टोकन वेरिफ़ायर',
    'Verify Receipt / Admit Card': 'रसीद / एडमिट कार्ड वेरिफ़ाई करें',
    'Hindi / Hinglish & Theme': 'हिन्दी / Hinglish व थीम',
    'Programs & Featured Mock Tests': 'प्रोग्राम व प्रमुख मॉक टेस्ट',
    'All Tests →': 'सभी टेस्ट →',
    'Explore Tests →': 'टेस्ट देखें →',
    'Apply Now →': 'अभी आवेदन करें →',
    'Campus Address:': 'कैंपस पता:',
    'Fee Receipt': 'शुल्क रसीद',
    'Admit Card': 'एडमिट कार्ड',
    'Show All Authorized': 'सभी अधिकृत दिखाएँ',
    'Filter Documents': 'डॉक्यूमेंट्स फ़िल्टर करें',
    'Rows Per Page': 'प्रति पेज पंक्तियाँ',
    'Open Document': 'डॉक्यूमेंट खोलें',
    'View Photo': 'फ़ोटो देखें',
    'Bilingual CBT Exams': 'द्विभाषी CBT परीक्षाएँ',
    'Unique 5/6-Digit Adm IDs': 'यूनिक 5/6-अंक प्रवेश संख्या',
    'QR Verified Admit Cards': 'QR सत्यापित एडमिट कार्ड',
    'Privacy-First Portal': 'गोपनीयता-सुरक्षित पोर्टल',
    'Courses & Exams': 'कोर्स व परीक्षाएँ',
    'Configured Classes, Batches & Bilingual Coaching Info': 'सेट की गई कक्षाएँ, बैच व द्विभाषी कोचिंग जानकारी',
    'Active Institute Modules': 'सक्रिय संस्थान मॉड्यूल',
    'Modular Services Control Panel': 'मॉड्यूलर सेवा कंट्रोल पैनल',
    'Switch the entire portal between English and natural Hindi/Hinglish anytime — Light & Dark modes included.': 'पूरे पोर्टल को कभी भी English और सरल हिन्दी / Hinglish में बदलें — Light और Dark मोड उपलब्ध।',
    'Attempt CBT mock tests using your 5- or 6-digit Admission No & DOB — or as a Walk-In Guest!': 'अपनी 5 या 6 अंकों की प्रवेश संख्या व जन्मतिथि से — या Walk-In Guest के रूप में CBT मॉक टेस्ट दें!',
    'Register online with automatic Hindi name transliteration — zero Aadhaar required.': 'ऑटो हिन्दी नाम अनुवाद के साथ ऑनलाइन रजिस्ट्रेशन करें — कोई आधार ज़रूरी नहीं।',
    'Centres': 'केंद्र / शाखाएँ',
    'Offline Exams': 'ऑफ़लाइन परीक्षाएँ',
    'Exam DB Hub': 'एग्ज़ाम DB हब',
    'QR Scanner': 'QR स्कैनर',
    'Privacy & DPDP': 'गोपनीयता व DPDP',
    'Audit Logs': 'ऑडिट लॉग्स',
    'Admin Profile': 'प्रशासक प्रोफ़ाइल',
    'My Workspace': 'मेरा कार्यक्षेत्र',
    'My Attendance': 'मेरी उपस्थिति',
    'My Payouts': 'मेरा भुगतान',
    'Marks & Exams': 'अंक व परीक्षाएँ',
    'Admissions': 'प्रवेश / एडमिशन',
    'Student Portal': 'छात्र पोर्टल',
    'Online Mock Tests': 'ऑनलाइन मॉक टेस्ट',
    'Results & Marks': 'परिणाम व अंक',
    'System Logs': 'सिस्टम लॉग्स',
    'Diagnostics': 'डायग्नोस्टिक्स',
    'Account Recovery & Tools': 'खाता रिकवरी व टूल्स',
    'Recover User ID': 'यूज़र ID रिकवर करें',
    'Reset Password': 'पासवर्ड रीसेट करें',
    'Sign In →': 'साइन इन करें →',
    'Global Multi-Role Academic Management Portal': 'एकीकृत बहु-भूमिका कोचिंग प्रबंधन पोर्टल',
    'Academic & Competitive Institute': 'अकादमिक व प्रतियोगी संस्थान',
    'Coaching Management Portal': 'कोचिंग प्रबंधन पोर्टल',
    'Active Classes:': 'सक्रिय कक्षाएँ:',
    'Classes:': 'कक्षाएँ:',
    'Batches:': 'बैच:',
    'Start →': 'शुरू करें →',
    'Paste verification token': 'वेरिफ़िकेशन टोकन पेस्ट करें',
    'Enter your password': 'अपना पासवर्ड दर्ज करें',
    'Website:': 'वेबसाइट:',
    'Phone:': 'फ़ोन:',
    'Email:': 'ईमेल:',
    'Admissions Closed': 'एडमिशन बंद हैं',
    'Open for:': 'उपलब्ध कक्षाएँ:',
    'Enquiries CRM': 'एडमिशन इन्क्वायरी (CRM)',
    'Bulk CSV Import': 'बल्क CSV इम्पोर्ट',
    'Fee Defaulters': 'बकाया शुल्क सूची',
    'Cash Register': 'कैश रजिस्टर व खर्च',
    'CBT Insights': 'CBT विश्लेषण व कमज़ोर टॉपिक',
    'Study Materials': 'स्टडी नोट्स व होमवर्क',
    'Classes & Batches': 'कक्षाएँ व बैच सेटअप',
    'Mistake Notebook': 'गलती नोटबुक (Mistakes)',
    'Progress Card': 'प्रोग्रेस कार्ड व स्ट्रीक',
    'Daily Cash Register & Expense Ledger': 'दैनिक कैश रजिस्टर व खर्च खाता',
    'Admission Enquiries & Lead Follow-Up': 'एडमिशन इन्क्वायरी व फ़ॉलो-अप',
    'Auto-Built Mistake Notebook': 'ऑटो-निर्मित गलती नोटबुक',
    'My Study Streak & Progress Card': 'मेरी स्टडी स्ट्रीक व प्रोग्रेस कार्ड',
    'System Diagnostics & Backup Health': 'सिस्टम डायग्नोस्टिक्स व बैकअप स्थिति',
    'Post-Test Weak-Topic & Question Health Insights': 'टेस्ट के बाद कमज़ोर टॉपिक व प्रश्न स्वास्थ्य रिपोर्ट',
    'Bulk Student CSV Import & Roster Export': 'बल्क छात्र CSV इम्पोर्ट व एक्सपोर्ट',
    'Study Notes, Formula Sheets & Homework': 'स्टडी नोट्स, फ़ॉर्मूला शीट व होमवर्क',

    // ── Identity, Profile & Dossier Fields ─────────────────────────────────
    'Name': 'नाम',
    'Full Name': 'पूरा नाम',
    'Full Name *': 'पूरा नाम *',
    'Student Name': 'छात्र का नाम',
    'Father / Mother': 'पिता / माता',
    "Father's Name": 'पिता का नाम',
    "Father's Name *": 'पिता का नाम *',
    "Father's / Guardian's Name": 'पिता / अभिभावक का नाम',
    "Mother's Name": 'माता का नाम',
    "Mother's Name *": 'माता का नाम *',
    'Guardian Name': 'अभिभावक का नाम',
    'Gender': 'लिंग',
    'Gender *': 'लिंग *',
    'Gender:': 'लिंग:',
    'Gender / DOB': 'लिंग / जन्म तिथि',
    'Male': 'पुरुष',
    'Female': 'महिला',
    'Other': 'अन्य',
    'Girl': 'महिला',
    'Boy': 'पुरुष',
    'Transgender': 'ट्रांसजेंडर',
    'Prefer not to say': 'बताना नहीं चाहते',
    'Date of Birth': 'जन्म तिथि',
    'Date of Birth *': 'जन्म तिथि *',
    'DOB': 'जन्म तिथि',
    'Age': 'आयु',
    'Username': 'यूज़रनेम',
    'Username *': 'यूज़रनेम *',
    'Email': 'ईमेल',
    'Email Address': 'ईमेल पता',
    'Mobile': 'मोबाइल',
    'Phone': 'फ़ोन',
    'Mobile Number': 'मोबाइल नंबर',
    'Mobile (10-Digit) / Email': 'मोबाइल (10-अंक) / ईमेल',
    'Mobile Number (Accepts +91 / 0 / 10 digits)': 'मोबाइल नंबर (+91 / 0 / 10 अंक)',
    'Emergency Mobile': 'आपातकालीन मोबाइल',
    'Emergency Contact': 'आपातकालीन संपर्क',
    'WhatsApp Number': 'व्हाट्सऐप नंबर',
    'Aadhaar': 'आधार',
    'Aadhaar Number': 'आधार संख्या',
    'Aadhaar / 12-Digit ID': 'आधार / 12-अंकीय आईडी',
    'Identity Document Type (Optional — Aadhaar NOT Mandatory)': 'पहचान पत्र का प्रकार (वैकल्पिक — आधार अनिवार्य नहीं)',
    'ID Document': 'पहचान पत्र',
    'Qualification': 'योग्यता',
    'Photo': 'फ़ोटो',
    'Student Photo': 'छात्र फ़ोटो',
    'Passport Photo': 'पासपोर्ट फ़ोटो',
    'Upload Photo': 'फ़ोटो अपलोड करें',
    'Profile & Postal Address': 'प्रोफ़ाइल एवं डाक पता',
    'Postal Address': 'डाक पता',
    'Global Postal Address': 'पूरा डाक पता',
    'Female Candidate Privacy Protection:': 'महिला अभ्यर्थी गोपनीयता सुरक्षा:',
    'Mobile, Email, and Aadhaar are masked here. To view unmasked contact details in an audited log, search this student on the': 'यहाँ मोबाइल, ईमेल और आधार गोपनीय रखे गए हैं। ऑडिट लॉग में पूरा विवरण देखने के लिए इस छात्र को खोजें:',
    'and click': 'और क्लिक करें',

    // ── Address & Geography ────────────────────────────────────────────────
    'Address': 'पता',
    'Village': 'गाँव',
    'Village / Locality': 'गाँव / मोहल्ला',
    'Village / City': 'गाँव / शहर',
    'Village / City *': 'गाँव / शहर *',
    'Village / Street / Locality': 'गाँव / गली / मोहल्ला',
    'Village / Street / Locality (min 3 chars)': 'गाँव / गली / मोहल्ला (कम से कम 3 अक्षर)',
    'Enter Village / Street (min 3 characters)': 'गाँव / गली लिखें (कम से कम 3 अक्षर)',
    'Village / Address': 'गाँव / पता',
    'Post Office': 'डाकघर',
    'Type or pick authentic Post Office': 'डाकघर लिखें या चुनें',
    'Police Station': 'थाना',
    'Block': 'प्रखंड',
    'Block / City': 'प्रखंड / शहर',
    'City / Block & Subdivision': 'शहर / प्रखंड एवं अनुमंडल',
    'City': 'शहर',
    'Locality': 'मोहल्ला / क्षेत्र',
    'Subdivision': 'अनुमंडल',
    'Subdivision (Bihar)': 'अनुमंडल (बिहार)',
    'Subdivision (optional)': 'अनुमंडल (वैकल्पिक)',
    'District': 'जिला',
    'District / County': 'जिला / क्षेत्र',
    'District / State / Country': 'जिला / राज्य / देश',
    'State': 'राज्य',
    'State / Province': 'राज्य / प्रांत',
    'State / Region': 'राज्य / क्षेत्र',
    'Country': 'देश',
    'Enter Country': 'देश का नाम लिखें',
    'PIN Code': 'पिन कोड',
    'Postal Code': 'पिन कोड',
    'PIN / Postal Code': 'पिन / डाक कोड',
    'PIN / Postal Code (6 Digits)': 'पिन कोड (6 अंक)',
    'PIN Code (6 Digits)': 'पिन कोड (6 अंक)',
    '6-digit PIN Code (e.g. 851133)': '6-अंकीय पिन कोड (जैसे 851133)',
    '-- Select State / UT --': '-- राज्य / केंद्रशासित प्रदेश चुनें --',
    '-- Select Subdivision --': '-- अनुमंडल चुनें --',
    'India': 'भारत',
    'Bihar': 'बिहार',
    'Uttar Pradesh': 'उत्तर प्रदेश',
    'Jharkhand': 'झारखंड',
    'West Bengal': 'पश्चिम बंगाल',
    'Delhi': 'दिल्ली',
    'Maharashtra': 'महाराष्ट्र',
    'Rajasthan': 'राजस्थान',
    'Madhya Pradesh': 'मध्य प्रदेश',
    'Gujarat': 'गुजरात',
    'Punjab': 'पंजाब',
    'Haryana': 'हरियाणा',
    'Uttarakhand': 'उत्तराखंड',
    'Odisha': 'ओडिशा',
    'Assam': 'असम',
    'Nepal': 'नेपाल',
    'Begusarai': 'बेगूसराय',
    'Teghra': 'तेघड़ा',
    'Barauni': 'बरौनी',
    'Bachhwara': 'बछवाड़ा',
    'Bhagwanpur': 'भगवानपुर',
    'Mansurchak': 'मंसूरचक',
    'Bakhri': 'बखरी',
    'Ballia': 'बलिया',
    'Balia': 'बलिया',
    'Manjhaul': 'मंझौल',
    'Cheria Bariarpur': 'चेरिया बरियारपुर',
    'Khodawandpur': 'खोदावंदपुर',
    'Chhaurahi': 'छौड़ाही',
    'Garhpura': 'गढ़पुरा',
    'Birpur': 'बीरपुर',
    'Dandari': 'डंडारी',
    'Matihani': 'मटिहानी',
    'Naokothi': 'नावकोठी',
    'Sahebpur Kamal': 'साहेबपुर कमाल',
    'Samho Akha Kurha': 'शाम्हो अकहा कुरहा',
    'Phulwaria': 'फुलवरिया',
    'Chakia': 'चकिया',
    'Zero Mile': 'जीरो माइल',
    'Patna': 'पटना',
    'Muzaffarpur': 'मुजफ्फरपुर',
    'Darbhanga': 'दरभंगा',
    'Samastipur': 'समस्तीपुर',
    'Khagaria': 'खगड़िया',
    'Lakhisarai': 'लखीसराय',
    'Munger': 'मुंगेर',
    'Gaya': 'गया',
    'Bhagalpur': 'भागलपुर',
    'Nalanda': 'नालंदा',
    'Vaishali': 'वैशाली',
    'Purnia': 'पूर्णिया',
    'Saharsa': 'सहरसा',
    'Madhubani': 'मधुबनी',
    'Sitamarhi': 'सीतामढ़ी',
    'Saran': 'सारण',
    'Siwan': 'सीवान',
    'Gopalganj': 'गोपालगंज',
    'East Champaran': 'पूर्वी चंपारण',
    'West Champaran': 'पश्चिम चंपारण',
    'Bhojpur': 'भोजपुर',
    'Rohtas': 'रोहतास',
    'Aurangabad': 'औरंगाबाद',
    'Nawada': 'नवादा',
    'Jamui': 'जमुई',
    'Katihar': 'कटिहार',
    'Araria': 'अररिया',
    'Kishanganj': 'किशनगंज',
    'Supaul': 'सुपौल',
    'Madhepura': 'मधेपुरा',

    // ── Academics, Batches, Classes, Roll & Admission ──────────────────────
    'Admission No': 'प्रवेश संख्या',
    'Admission No:': 'प्रवेश संख्या:',
    'Admission Number': 'प्रवेश संख्या',
    'Adm No': 'प्रवेश सं.',
    'Admission Date': 'प्रवेश तिथि',
    'Roll': 'रोल',
    'Roll No': 'रोल नंबर',
    'Class Roll No': 'कक्षा रोल नंबर',
    'Class': 'कक्षा',
    'Batch': 'बैच',
    'Stream': 'संकाय',
    'Session': 'सत्र',
    'Academic Session': 'शैक्षणिक सत्र',
    'Primary Year *': 'मुख्य वर्ष *',
    'Class / Batch / Stream': 'कक्षा / बैच / संकाय',
    'Morning': 'सुबह',
    'Morning Batch': 'सुबह का बैच',
    'Afternoon': 'दोपहर',
    'Afternoon Batch': 'दोपहर का बैच',
    'Evening': 'शाम',
    'Evening Batch': 'शाम का बैच',
    'Weekend': 'सप्ताहांत',
    'Science': 'विज्ञान',
    'Commerce': 'वाणिज्य',
    'Arts': 'कला',
    'General': 'सामान्य',
    'All Classes': 'सभी कक्षाएँ',
    'All Batches': 'सभी बैच',
    'All Subjects': 'सभी विषय',
    'All Streams': 'सभी संकाय',
    'Class Teacher': 'कक्षा शिक्षक',
    'Class Teacher (Optional)': 'कक्षा शिक्षक (वैकल्पिक)',
    'Subject Teacher': 'विषय शिक्षक',
    'Assigned Subject Teacher': 'आवंटित विषय शिक्षक',
    'Not Assigned': 'आवंटित नहीं',
    'English': 'अंग्रेज़ी',
    'Hindi': 'हिंदी',
    'Mathematics': 'गणित',
    'Physics': 'भौतिकी',
    'Chemistry': 'रसायन विज्ञान',
    'Biology': 'जीव विज्ञान',
    'History': 'इतिहास',
    'Geography': 'भूगोल',
    'Hindi (हिन्दी)': 'हिंदी (हिन्दी)',

    // ── Fees, Attendance & Dashboard ───────────────────────────────────────
    'Attendance & Recent Fees': 'उपस्थिति एवं हालिया शुल्क',
    'Attendance:': 'उपस्थिति:',
    'Present': 'उपस्थित',
    'Absent': 'अनुपस्थित',
    'Leave': 'अवकाश',
    'Present Today': 'आज उपस्थित',
    'Period': 'अवधि',
    'Month / Period': 'माह / अवधि',
    'Month': 'माह',
    'Year': 'वर्ष',
    'Date': 'तिथि',
    'Time': 'समय',
    'Time (UTC)': 'समय (UTC)',
    'Timestamp': 'समय-चिह्न',
    'Timing': 'समय',
    'Amount': 'राशि',
    'Receipt': 'रसीद',
    'Receipt / Status': 'रसीद / स्थिति',
    'Payment Date': 'भुगतान तिथि',
    'Mode': 'माध्यम',
    'Medium': 'माध्यम',
    'Cash': 'नकद',
    'UPI': 'यूपीआई',
    'Bank Transfer': 'बैंक ट्रांसफर',
    'Paid': 'भुगतान हो गया',
    'Unpaid': 'बकाया',
    'Due': 'देय / बकाया',
    'Partial': 'आंशिक',
    'No fee payments yet.': 'अभी तक कोई शुल्क भुगतान नहीं हुआ है।',
    'Monthly Tuition Fee': 'मासिक शिक्षण शुल्क',
    'Tuition Fee': 'शिक्षण शुल्क',
    'Transport Fee': 'परिवहन शुल्क',
    'Collect Fee & Generate Receipt': 'शुल्क जमा करें व रसीद बनाएँ',
    'Collect Fee / Update Period Status': 'शुल्क संग्रह / स्थिति अपडेट',
    'Load Recent Receipts': 'हालिया रसीदें लोड करें',
    'Load Report': 'रिपोर्ट लोड करें',
    'Mark Page Present': 'पृष्ठ को उपस्थित चिह्नित करें',
    'Mark Break': 'अवकाश चिह्नित करें',
    'Clear Unpaid': 'बकाया साफ़ करें',
    'Count Only (P / A / L / %)': 'केवल गणना (P / A / L / %)',
    'Tap to Auto-Save (P / A / L)': 'ऑटो-सेव हेतु टैप करें (P / A / L)',
    'Active Students': 'सक्रिय छात्र',
    'Active Faculty': 'सक्रिय शिक्षक',
    'Total Students': 'कुल छात्र',
    'Total Faculty': 'कुल शिक्षक',
    'Pending Approvals': 'लंबित स्वीकृतियाँ',
    'Fees Collected': 'एकत्रित शुल्क',
    'Upcoming Exams': 'आगामी परीक्षाएँ',
    'Quick Student Search': 'त्वरित छात्र खोज',
    'Student Name (Typo Search)': 'छात्र नाम (त्वरित खोज)',
    'Quick Search (Optional)': 'त्वरित खोज (वैकल्पिक)',
    'Institute Operations Snapshot': 'संस्थान संचालन झलक',
    'Ask a Doubt': 'संदेह पूछें',
    'Leave Requests': 'अवकाश आवेदन',
    'Class Timetable': 'कक्षा समय-सारिणी',
    'Homework': 'गृहकार्य',
    'Pending Administrator Approval': 'प्रशासक अनुमोदन लंबित',
    'Manage Online CBT': 'ऑनलाइन CBT प्रबंधन',
    'Total': 'कुल',
    'Remarks': 'टिप्पणी',
    'Reason': 'कारण',
    'Details': 'विवरण',
    'Category': 'श्रेणी',
    'Scope': 'दायरा',
    'Type': 'प्रकार',
    'Code': 'कोड',
    'Ref': 'संदर्भ',
    'Actor': 'कर्ता',
    'By': 'द्वारा',

    // ── Auth & Login ───────────────────────────────────────────────────────
    'Sign In': 'साइन इन करें',
    'Username / Email / Mobile / Admission No': 'यूज़रनेम / ईमेल / मोबाइल / प्रवेश संख्या',
    'Password': 'पासवर्ड',
    'Password *': 'पासवर्ड *',
    'Forgot Password?': 'पासवर्ड भूल गए?',
    'Recover ID': 'आईडी पुनः प्राप्त करें',
    'Back to Login': 'लॉगिन पर वापस जाएँ',
    '← Back to Login': '← लॉगिन पर वापस जाएँ',
    'Continue': 'आगे बढ़ें',
    'Login': 'लॉगिन',

    // ── Guest Examination Entry & Confirm ──────────────────────────────────
    'Registered Student': 'पंजीकृत छात्र',
    'Walk-In / Unregistered': 'वॉक-इन / अपंजीकृत',
    'Walk-In / Unregistered Guest': 'वॉक-इन / अपंजीकृत अभ्यर्थी',
    '5-Digit Admission Number *': '5-अंकों की प्रवेश संख्या *',
    '5-Digit Admission Number': '5-अंकों की प्रवेश संख्या',
    'Date of Birth (DD-MM-YYYY or YYYY-MM-DD) *': 'जन्म तिथि (DD-MM-YYYY या YYYY-MM-DD) *',
    'Verify Candidate Identity →': 'अभ्यर्थी की पहचान सत्यापित करें →',
    'Continue to Mock Tests →': 'मॉक टेस्ट पर जाएँ →',
    'Confirm Your Identity': 'अपनी पहचान की पुष्टि करें',
    'Candidate Name': 'अभ्यर्थी का नाम',
    'No, Re-enter Details': 'नहीं, विवरण फिर से भरें',
    "Yes, That's Me →": 'हाँ, यह मैं हूँ →',
    'Rate-limited & time-limited session': 'सुरक्षित एवं समय-सीमित सत्र',
    'Enter your 5-digit Admission Number and Date of Birth to take eligible online mock tests without signing in.': 'बिना साइन इन किए पात्र ऑनलाइन मॉक टेस्ट देने के लिए अपनी 5-अंकों की प्रवेश संख्या और जन्म तिथि दर्ज करें।',
    'Not registered yet? Enter your name and village to attempt public CBT mock tests directly.': 'अभी तक पंजीकृत नहीं हैं? सार्वजनिक CBT मॉक टेस्ट सीधे देने के लिए अपना नाम और गाँव दर्ज करें।',
    'Online CBT Mock Test Series': 'ऑनलाइन CBT मॉक टेस्ट श्रृंखला',
    'Attempt via Guest Portal →': 'अतिथि पोर्टल से परीक्षा दें →',
    'Guest Exam Entry': 'अतिथि परीक्षा प्रवेश',
    'Start Test →': 'टेस्ट शुरू करें →',
    'My Test Hub': 'मेरा टेस्ट केंद्र',
    'No Published Mock Tests': 'कोई प्रकाशित मॉक टेस्ट उपलब्ध नहीं है',
    'Please confirm that the candidate details below belong to you before viewing eligible examinations.': 'पात्र परीक्षाएँ देखने से पहले पुष्टि करें कि नीचे दिए गए विवरण आपके हैं।',

    // ── Admissions & Approvals ─────────────────────────────────────────────
    'Admissions & Profile Edit Approvals': 'प्रवेश एवं प्रोफ़ाइल संशोधन स्वीकृतियाँ',
    'Student Applications': 'छात्र आवेदन',
    'Faculty Applications': 'शिक्षक आवेदन',
    'Student Profile Edits': 'छात्र प्रोफ़ाइल संशोधन',
    'Faculty Profile Edits': 'शिक्षक प्रोफ़ाइल संशोधन',
    'Pending Student Applications': 'लंबित छात्र आवेदन',
    'Pending Faculty Applications': 'लंबित शिक्षक आवेदन',
    'Pending Student Core Profile Edit Requests': 'लंबित छात्र प्रोफ़ाइल संशोधन अनुरोध',
    'Pending Faculty Profile Edit Requests': 'लंबित शिक्षक प्रोफ़ाइल संशोधन अनुरोध',
    'Expand': 'खोलें',
    'Collapse': 'बंद करें',
    'Preview & Decide': 'पूर्वावलोकन व निर्णय',
    'Confirm & Approve': 'पुष्टि करें व स्वीकृत करें',
    'Reject': 'अस्वीकार करें',
    'Approve': 'स्वीकृत करें',
    'Applicant': 'आवेदक',
    'Applied Subject': 'आवेदित विषय',
    'Contact': 'संपर्क',
    'Submitted': 'जमा तिथि',
    'Review': 'समीक्षा',
    'Requested At': 'अनुरोध तिथि',
    'Fields Requested': 'माँगे गए बदलाव',
    'No pending student applications.': 'कोई लंबित छात्र आवेदन नहीं है।',
    'No pending faculty applications.': 'कोई लंबित शिक्षक आवेदन नहीं है।',
    'No pending student profile edit requests.': 'कोई लंबित छात्र प्रोफ़ाइल संशोधन अनुरोध नहीं है।',
    'No pending faculty edit requests.': 'कोई लंबित शिक्षक प्रोफ़ाइल संशोधन अनुरोध नहीं है।',
    'Application Preview': 'आवेदन पूर्वावलोकन',
    'Complete Filled Application / Full Profile Details': 'भरे हुए आवेदन / प्रोफ़ाइल का पूरा विवरण',
    'Highlighted Requested Updates': 'प्रमुख अनुरोधित बदलाव',
    'Click Expand on any queue above to inspect pending items': 'लंबित आवेदन देखने के लिए ऊपर किसी भी सूची पर खोलें क्लिक करें',

    // ── Common Actions, Buttons & Dialogs ──────────────────────────────────
    'Select': 'चुनें',
    '-- Select --': '-- चुनें --',
    'Save': 'सहेजें',
    'Save Changes': 'बदलाव सहेजें',
    'Save Marks': 'अंक सहेजें',
    'Submit': 'जमा करें',
    'Delete': 'हटाएँ',
    'Remove': 'हटाएँ',
    'Edit': 'संपादित करें',
    'View': 'देखें',
    'Apply': 'लागू करें',
    'Update': 'अपडेट करें',
    'Search': 'खोजें',
    'Filter': 'फ़िल्टर',
    'Reset': 'रीसेट',
    'Back': 'पीछे',
    'Next': 'अगला',
    'Previous': 'पिछला',
    'Cancel': 'रद्द करें',
    'Close': 'बंद करें',
    'Print': 'प्रिंट करें',
    'Reopen': 'पुनः खोलें',
    'Archive': 'संग्रहित करें',
    'Export CSV': 'CSV निर्यात',
    'Export JSON': 'JSON निर्यात',
    'Download': 'डाउनलोड करें',
    'Action': 'कार्रवाई',
    'Actions': 'कार्रवाइयाँ',
    'Status': 'स्थिति',
    'Active': 'सक्रिय',
    'Inactive': 'निष्क्रिय',
    'Pending': 'लंबित',
    'Approved': 'स्वीकृत',
    'Rejected': 'अस्वीकार',
    'Closed': 'बंद',
    'All': 'सभी',
    'Yes': 'हाँ',
    'No': 'नहीं',
    'Copy': 'कॉपी',
    'Regenerate': 'पुनः बनाएँ',
    'Loading...': 'लोड हो रहा है...',
    'Title *': 'शीर्षक *',
    'Message *': 'संदेश *',
    'Legal Basis': 'कानूनी आधार',
    'Delete this student permanently?': 'क्या आप इस छात्र को स्थायी रूप से हटाना चाहते हैं?',
    'Delete this record permanently?': 'क्या आप इस रिकॉर्ड को स्थायी रूप से हटाना चाहते हैं?',
    'Are you sure?': 'क्या आप सुनिश्चित हैं?',

    // ── Exams, Seating & CBT ───────────────────────────────────────────────
    'Exam Date': 'परीक्षा तिथि',
    'Max Marks': 'अधिकतम अंक',
    'Pass Marks': 'उत्तीर्ण अंक',
    'Results': 'परिणाम',
    'Score': 'अंक',
    'Room': 'कक्ष',
    'Room No': 'कक्ष सं.',
    'Room Name': 'कक्ष नाम',
    'Room / Seat': 'कक्ष / सीट',
    'Bench': 'बेंच',
    'Seat': 'सीट',
    'Exam-Day Attendance': 'परीक्षा-दिवस उपस्थिति',
    'Whole Exam (All Eligible Classes)': 'पूरी परीक्षा (सभी पात्र कक्षाएँ)',
    'Create New Exam': 'नई परीक्षा बनाएँ',
    'Exam-Day QR Scanner': 'परीक्षा-दिवस QR स्कैनर',
    'Release Admit Cards': 'प्रवेश पत्र जारी करें',
    'Hide Admit Cards': 'प्रवेश पत्र छिपाएँ',
    'Publish Results': 'परिणाम प्रकाशित करें',
    'Unpublish Results': 'परिणाम अप्रकाशित करें',
    'Shuffle & Assign Numeric Roll Numbers': 'फेरबदल कर रोल नंबर आवंटित करें',
    'Print Bench Roll Slips': 'बेंच रोल पर्ची प्रिंट करें',
    'Notice-Board Charts': 'सूचना पट्ट चार्ट',
    'Offline Sign-In Roster': 'ऑफलाइन उपस्थिति पत्रक',
    'Add / Update Exam Room': 'परीक्षा कक्ष जोड़ें / अपडेट करें',
    'Save Room': 'कक्ष सहेजें',
    'Easy Fix / Swap Bench Seat & Unique Roll Number': 'बेंच सीट और रोल नंबर आसानी से बदलें / सुधारें',
    'Update / Swap Bench Seat': 'बेंच सीट अपडेट / स्वैप करें',
    'Total Score': 'कुल अंक',
    'Rank & Percentile': 'रैंक व पर्सेंटाइल',
    'Accuracy': 'सटीकता',
    'Time Taken': 'लिया गया समय',
    'Score Distribution': 'अंक वितरण',
    'Top Rankers': 'शीर्ष रैंकर',
    'Sectional & Subject Breakdown': 'खंड व विषय विश्लेषण',
    'Detailed Solutions & Review': 'विस्तृत हल व समीक्षा',
    'Reattempt': 'पुनः प्रयास करें',
    'Practice Missed Qs': 'छूटे/गलत प्रश्नों का अभ्यास',
    'Go to Tests': 'टेस्ट सूची पर जाएँ',
    'Test Instructions': 'परीक्षा निर्देश',
    'Read the following instructions carefully:': 'निम्नलिखित निर्देशों को ध्यान से पढ़ें:',
    'Choose your default language *': 'अपनी डिफ़ॉल्ट भाषा चुनें *',
    'I have understood and agree to all the instructions.': 'मैंने सभी निर्देश पढ़ लिए हैं और मैं उनसे सहमत हूँ।',
    'I am ready to begin': 'मैं शुरू करने के लिए तैयार हूँ',
    'Total Questions': 'कुल प्रश्न',
    'Subject': 'विषय',
    'Subject *': 'विषय *',
    'Difficulty': 'कठिनाई',
    'Add Question': 'प्रश्न जोड़ें',
    'Save Question': 'प्रश्न सहेजें',
    'Duplicate': 'प्रतिलिपि',
    'Upload & Import': 'अपलोड व आयात करें',
    'Single-Correct MCQ': 'एकल-सही MCQ',
    'Multiple-Correct MCQ': 'बहु-सही MCQ',
    'Match the Following (Table)': 'सुमेलित कीजिए (तालिका)',
    'Add / Edit Match Table': 'मिलान तालिका जोड़ें / संपादित करें',
    'Match List I & List II (4×2)': 'सूची I व सूची II (4×2)',
    'Fill Match Codes (A/B/C/D)': 'कूट विकल्प भरें (A/B/C/D)',
    'English Table': 'अंग्रेज़ी तालिका',
    'Hindi Table (Optional)': 'हिंदी तालिका (वैकल्पिक)',
    'Live CBT Table Preview': 'लाइव CBT तालिका पूर्वावलोकन',
    'Clear Table': 'तालिका साफ़ करें',
    'List I': 'सूची I',
    'List II': 'सूची II',
    'Upload File': 'फ़ाइल अपलोड करें',
    'Paste AI JSON / HTML': 'AI JSON / HTML पेस्ट करें',
    'Parse & Import Pasted Output': 'पेस्ट किए गए आउटपुट को आयात करें',
    'Copy Master Prompt': 'मास्टर प्रॉम्प्ट कॉपी करें',
    'Download Prompt (.txt)': 'प्रॉम्प्ट डाउनलोड (.txt)',
    'Download Sample JSON': 'नमूना JSON डाउनलोड करें',
    'Question Bank Only': 'केवल प्रश्न बैंक में',
    'Auto-create New Draft Mock Test': 'नया ड्राफ्ट मॉक टेस्ट बनाएँ',
    'AI Generated': 'AI जनरेटेड',
    'Mark as [AI Generated]': '[AI Generated] के रूप में चिह्नित करें',
    'Output Format': 'आउटपुट फ़ॉर्मेट',
    'Exam Name / Category': 'परीक्षा का नाम / श्रेणी',
    'Default Marking Scheme': 'डिफ़ॉल्ट अंक योजना',
    'Language Mode': 'भाषा मोड',
    'Cancel Edit': 'संपादन रद्द करें',
    'Please wait': 'कृपया प्रतीक्षा करें',
    'Too many failed attempts': 'अधिक गलत प्रयास हुए',

    // ── AI Assistant Widget ────────────────────────────────────────────────
    'Send': 'भेजें',
    'Clear': 'साफ़ करें',
    'Clear Cache': 'कैश साफ़ करें',
    'Stop': 'रोकें',
    'Server AI': 'सर्वर AI',
    'Server AI (Instant)': 'सर्वर AI (त्वरित)',
    'Browser Local': 'ब्राउज़र लोकल',
    'Browser Local (Offline Pack)': 'ब्राउज़र लोकल (ऑफलाइन पैक)',
    'Browser Local (Math + Pack)': 'ब्राउज़र लोकल (गणित + पैक)',
    'Local WebGPU AI Ready': 'लोकल WebGPU AI तैयार',
    'Download Offline Pack': 'ऑफलाइन पैक डाउनलोड करें',
    'Download Offline Pack (<1 MB)': 'ऑफलाइन पैक डाउनलोड करें (<1 MB)',
    'Offline Pack Cached': 'ऑफलाइन पैक सेव है',
    'Study, Math & Portal Assistant': 'अध्ययन, गणित व पोर्टल सहायक',
    'Private Hybrid AI': 'निजी हाइब्रिड AI',
    'Instant Server AI + Optional Browser Local Cache': 'त्वरित सर्वर AI + वैकल्पिक ब्राउज़र लोकल कैश',
    'Server AI ready! Optionally download the offline pack or WebGPU model to run locally in your browser.': 'सर्वर AI तैयार है! चाहें तो ऑफलाइन पैक या WebGPU मॉडल अपने ब्राउज़र में डाउनलोड करें।',
    'Try: solve 2x+5=13, d/dx(3x^2+5x), or ask help...': 'जैसे: solve 2x+5=13, 15% of 800, या बिहार GK पूछें...',
    'Preparing...': 'तैयारी हो रही है...',

    // ── Complete Audit Coverage (Landing, CBT, Registration, Admin, Teacher, Student) ──
    'Excellence in Education, Transparency in Management': 'शिक्षा में उत्कृष्टता, प्रबंधन में पारदर्शिता',
    'Digital Attendance & Live Insights': 'डिजिटल उपस्थिति व लाइव रिपोर्ट',
    'Paper-Saving A4 Fee Slips & QR Verification': 'पेपर-सेविंग A4 शुल्क रसीद व QR सत्यापन',
    'Scheduled Exams, Instant Admit Cards & Report Cards': 'नियोजित परीक्षाएँ, तुरंत प्रवेश पत्र व रिपोर्ट कार्ड',
    'No public notices right now. Enrolled students & faculty can sign in to view internal updates.': 'अभी कोई सार्वजनिक सूचना नहीं है। नामांकित छात्र व शिक्षक आंतरिक अपडेट देखने के लिए साइन इन करें।',
    'Nursery': 'नर्सरी',
    'LKG': 'एलकेजी',
    'UKG': 'यूकेजी',
    'Undergraduate': 'स्नातक',
    'Postgraduate': 'स्नातकोत्तर',
    'Competitive': 'प्रतियोगी परीक्षा',
    'Foundation': 'फाउंडेशन',
    'Target': 'टारगेट',
    'All Tests': 'सभी टेस्ट',
    'Chapter Test': 'अध्याय टेस्ट',
    'Full Test': 'फुल टेस्ट',
    'Subject Test': 'विषय टेस्ट',
    'Practice': 'अभ्यास',
    'Published Tests by Category': 'श्रेणी अनुसार प्रकाशित टेस्ट',
    'Search tests…': 'टेस्ट खोजें…',
    'Search tests...': 'टेस्ट खोजें...',
    'All Categories': 'सभी श्रेणियाँ',
    'Bilingual (English / हिन्दी) competitive exams with server-authoritative timers — open to Registered & Walk-In Guests.': 'सर्वर-सिंक टाइमर के साथ द्विभाषी (English / हिन्दी) प्रतियोगी परीक्षाएँ — नामांकित व अतिथि छात्रों के लिए उपलब्ध।',
    'Choose Registered Student (Admission No + DOB) or Walk-In Guest to attempt eligible CBT mock tests.': 'CBT मॉक टेस्ट देने के लिए नामांकित छात्र (प्रवेश संख्या + जन्म तिथि) या अतिथि विकल्प चुनें।',
    'Admission Number (5 or 6 Digits) *': 'प्रवेश संख्या (5 या 6 अंक) *',
    'Student Full Name (English) *': 'छात्र का पूरा नाम (English) *',
    'Password (min 6 chars) *': 'पासवर्ड (कम से कम 6 अक्षर) *',
    'Mobile Number *': 'मोबाइल नंबर *',
    'Primary Subject': 'मुख्य विषय',
    'Contact OTP Verification': 'संपर्क OTP सत्यापन',
    'Send OTP': 'OTP भेजें',
    'Verify OTP': 'OTP सत्यापित करें',
    'Administrator Control Center': 'प्रशासक नियंत्रण केंद्र',
    'First-Time Setup Incomplete': 'प्रारंभिक सेटअप अधूरा है',
    'Needs Attention Today': 'आज ध्यान देने योग्य कार्य',
    'Daily Health Rings': 'दैनिक प्रगति रिंग',
    'Backup: No Backup Yet': 'बैकअप: अभी कोई बैकअप नहीं',
    'Backup: Healthy': 'बैकअप: सुरक्षित',
    'Fee Breakdown': 'शुल्क विवरण',
    'Concession': 'छूट',
    'Collect': 'शुल्क जमा',
    'Filter Defaulters': 'बकायेदार फ़िल्टर करें',
    'Fee Defaulters & Concession Discounts': 'शुल्क बकायेदार व छूट',
    'Unpaid Students': 'बकायेदार छात्र',
    'Estimated Pending Total': 'अनुमानित बकाया राशि',
    'Protected': 'सुरक्षित',
    'Faculty Workspace': 'शिक्षक कार्यक्षेत्र',
    'Student Attendance': 'छात्र उपस्थिति',
    'Fee Collection': 'शुल्क संग्रह',
    'Online CBT & Bank': 'ऑनलाइन CBT व प्रश्न बैंक',
    'Admissions Queue': 'प्रवेश स्वीकृति सूची',
    'Approvals Queue': 'स्वीकृति सूची',
    'Faculty Hub': 'शिक्षक केंद्र',
    'Pending Admissions': 'लंबित प्रवेश',
    'Profile Completion': 'प्रोफ़ाइल पूर्णता',
    'Paid Fee Receipts': 'भुगतान शुल्क रसीदें',
    'Exam Results': 'परीक्षा परिणाम',
    'Academic Profile Overview': 'शैक्षणिक प्रोफ़ाइल सारांश',
    'Location': 'स्थान',
    'Upload Photo & ID Document': 'फ़ोटो व वैकल्पिक दस्तावेज़ अपलोड करें',
    'Optional Supporting Document': 'वैकल्पिक सहायक दस्तावेज़',
    'Print PDF': 'PDF प्रिंट करें',
    'Print Attempted Paper (PDF)': 'प्रयास किया गया पेपर प्रिंट करें (PDF)',
    'Download Answer Key PDF': 'उत्तर कुंजी PDF डाउनलोड करें'
  };

  var _normMap = {};
  Object.keys(DICT).forEach(function (k) {
    _normMap[k.trim().toLowerCase()] = DICT[k];
  });

  function lookupExact(txt) {
    var t = String(txt || '').trim();
    if (!t) return null;
    if (_normMap[t.toLowerCase()]) return _normMap[t.toLowerCase()];
    // Trailing colon variant e.g. "Attendance:" -> "Attendance"
    if (t.endsWith(':') && _normMap[t.slice(0, -1).trim().toLowerCase()]) {
      return _normMap[t.slice(0, -1).trim().toLowerCase()] + ':';
    }
    return null;
  }

  function translateAtom(seg) {
    var s = String(seg || '').trim();
    if (!s) return null;
    // Skip URLs, emails, pure codes/numbers, dates
    if (/^(https?:\/\/|\/|@|#|\+?\d[\d\s\-.:/]+$)/i.test(s) || /^[\w.\-]+@[\w.\-]+\.\w+$/.test(s)) {
      return null;
    }

    var exact = lookupExact(s);
    if (exact) return exact;

    // Leading emoji/symbol + core + trailing (N) / * / → / ← / :
    var m = s.match(/^([^\wA-Za-zÀ-ÿ\u0900-\u097F]+)?([A-Za-z][A-Za-z0-9 &/'\-–→←,().]+?)(\s*\(\d+\)|\s*\*|\s*:|\s*→|\s*←)?$/);
    if (m) {
      var core = (m[2] || '').trim();
      var hc = lookupExact(core);
      if (hc) return (m[1] || '') + hc + (m[3] || '');
    }

    // Structured patterns
    var r;
    if ((r = s.match(/^Admission\s*#(\S+)$/i))) return 'प्रवेश संख्या #' + r[1];
    if ((r = s.match(/^(?:Class\s+)+(\d+[A-Za-z]?)\s*\(([^)]+)\)$/i))) {
      var bt = lookupExact(r[2]) || r[2];
      return 'कक्षा ' + r[1] + ' (' + bt + ')';
    }
    if ((r = s.match(/^(?:Class\s+)+(\d+[A-Za-z]?)$/i))) return 'कक्षा ' + r[1];
    if ((r = s.match(/^Roll\s+(\S+)$/i))) return 'रोल ' + r[1];
    if ((r = s.match(/^Student Dossier\s*[—–\-]\s*(.+)$/i))) return 'छात्र डोज़ियर — ' + r[1];
    if ((r = s.match(/^Published Tests\s*\((\d+)\)$/i))) return 'प्रकाशित टेस्ट (' + r[1] + ')';
    if ((r = s.match(/^Pending Student Applications\s*\((\d+)\)$/i))) return 'लंबित छात्र आवेदन (' + r[1] + ')';
    if ((r = s.match(/^Pending Faculty Applications\s*\((\d+)\)$/i))) return 'लंबित शिक्षक आवेदन (' + r[1] + ')';
    if ((r = s.match(/^(\d+)\s+Present,\s*(\d+)\s+Absent,\s*(\d+)\s+Leave\s*\((\d+)\s+total\)$/i))) {
      return r[1] + ' उपस्थित, ' + r[2] + ' अनुपस्थित, ' + r[3] + ' अवकाश (कुल ' + r[4] + ')';
    }
    if ((r = s.match(/^--\s*Select Block\s*\(([^)]+)\)\s*--$/i))) {
      return '-- प्रखंड चुनें (' + (lookupExact(r[1]) || r[1]) + ') --';
    }
    if ((r = s.match(/^--\s*Select Police Station\s*\(([^)]+)\)\s*--$/i))) {
      return '-- थाना चुनें (' + (lookupExact(r[1]) || r[1]) + ') --';
    }
    if ((r = s.match(/^Marks\s*\(Max\s*(\d+)\)$/i))) return 'अंक (अधिकतम ' + r[1] + ')';
    if ((r = s.match(/^(\d+)\s+total$/i))) return 'कुल ' + r[1];
    if ((r = s.match(/^(\d+)\s+test\(s\)$/i))) return r[1] + ' टेस्ट';
    if ((r = s.match(/^(\d+)\s+Tests?$/i))) return r[1] + ' टेस्ट';
    if ((r = s.match(/^(\d+)\s+Mins?$/i))) return r[1] + ' मिनट';
    if ((r = s.match(/^(\d+)\s+Qs?\s*[•·]\s*(\d+)\s+Marks?$/i))) return r[1] + ' प्रश्न • ' + r[2] + ' अंक';
    if ((r = s.match(/^Today\s*Cash:\s*(.+)$/i))) return 'आज की नकदी: ' + r[1];
    if ((r = s.match(/^Enquiries\s*Due:\s*(\d+)$/i))) return 'लंबित पूछताछ: ' + r[1];

    // Village / PO / PS / District prefixed data strings e.g. "Village: Banwaripur"
    var kv = s.match(/^(Village|Vill|Post Office|P\.?O\.?|Police Station|P\.?S\.?|Block|Subdivision|District|Dist|State|PIN|Gender|Father|Mother|Class|Batch|Roll|Adm(?:ission)?(?:\s+No)?)\s*[:\-]\s*(.+)$/i);
    if (kv) {
      var keyMap = {
        'village': 'गाँव', 'vill': 'गाँव',
        'post office': 'डाकघर', 'po': 'डाकघर', 'p.o.': 'डाकघर',
        'police station': 'थाना', 'ps': 'थाना', 'p.s.': 'थाना',
        'block': 'प्रखंड', 'subdivision': 'अनुमंडल',
        'district': 'जिला', 'dist': 'जिला',
        'state': 'राज्य', 'pin': 'पिन कोड',
        'gender': 'लिंग', 'father': 'पिता', 'mother': 'माता',
        'class': 'कक्षा', 'batch': 'बैच', 'roll': 'रोल',
        'adm': 'प्रवेश सं.', 'admission': 'प्रवेश संख्या',
        'adm no': 'प्रवेश सं.', 'admission no': 'प्रवेश संख्या'
      };
      var kHi = keyMap[kv[1].toLowerCase().replace(/\s+/g, ' ')] || kv[1];
      var valTr = translateAtom(kv[2]) || kv[2];
      return kHi + ': ' + valTr;
    }

    return null;
  }

  function translatePhrase(raw) {
    var s = String(raw || '');
    var trimmed = s.trim();
    if (!trimmed || trimmed.length > 220) return null;

    var direct = translateAtom(trimmed);
    if (direct !== null && direct !== trimmed) {
      return s.replace(trimmed, direct);
    }

    // Compound delimiter split (" • ", " / ", " — ", ", ")
    var delims = [' • ', ' · ', ' — ', ' / ', ', '];
    for (var i = 0; i < delims.length; i++) {
      var d = delims[i];
      if (trimmed.indexOf(d) !== -1) {
        var parts = trimmed.split(d);
        var changed = false;
        var outParts = parts.map(function (p) {
          var pt = p.trim();
          var tr = translateAtom(pt);
          if (tr !== null && tr !== pt) {
            changed = true;
            return tr;
          }
          // Nested sub-delimiter e.g. "Class 10 (Morning)" or "Begusarai, Bihar"
          if (d !== ', ' && pt.indexOf(', ') !== -1) {
            var sub = translatePhrase(pt);
            if (sub !== null && sub !== pt) { changed = true; return sub; }
          }
          return p;
        });
        if (changed) return s.replace(trimmed, outParts.join(d));
      }
    }

    // Conservative inline word replacement for common field labels in mixed prose
    if (/[A-Za-z]/.test(trimmed) && !/https?:\/\/|@/.test(trimmed) && trimmed.length <= 160) {
      var inline = trimmed
        .replace(/\bStudent Dossier\b/gi, 'छात्र डोज़ियर')
        .replace(/\bPost Office\b/gi, 'डाकघर')
        .replace(/\bPolice Station\b/gi, 'थाना')
        .replace(/\bDate of Birth\b/gi, 'जन्म तिथि')
        .replace(/\bAdmission Number\b/gi, 'प्रवेश संख्या')
        .replace(/\bAdmission No\b/gi, 'प्रवेश संख्या')
        .replace(/\bPIN Code\b/gi, 'पिन कोड')
        .replace(/\bVillage\b/gi, 'गाँव')
        .replace(/\bDistrict\b/gi, 'जिला')
        .replace(/\bSubdivision\b/gi, 'अनुमंडल')
        .replace(/\bWard\b/gi, 'वार्ड');
      if (inline !== trimmed) return s.replace(trimmed, inline);
    }

    return null;
  }

  function shouldSkip(el) {
    if (!el) return true;
    var cur = el;
    while (cur && cur.nodeType === 1) {
      var tag = cur.tagName;
      if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'CODE' || tag === 'PRE' || tag === 'TEXTAREA') return true;
      if (cur.hasAttribute('data-no-translate') || cur.classList.contains('cbt-runner')) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  function translateOptions(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('option').forEach(function (opt) {
      if (shouldSkip(opt)) return;
      // Preserve canonical opt.value untouched!
      var curText = opt.textContent || '';
      var tr = translatePhrase(curText);
      if (tr !== null && tr !== curText) {
        opt.textContent = tr;
      }
    });
  }

  function translateTree(root) {
    if (!root || root.nodeType !== 1) return;
    if (shouldSkip(root)) return;

    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    var node;
    while ((node = walker.nextNode())) {
      if (!node.nodeValue || !node.nodeValue.trim()) continue;
      var parent = node.parentElement;
      if (shouldSkip(parent)) continue;
      if (parent && parent.tagName === 'OPTION') continue; // handled by translateOptions
      var tr = translatePhrase(node.nodeValue);
      if (tr !== null && tr !== node.nodeValue) {
        node.nodeValue = tr;
      }
    }

    translateOptions(root);

    root.querySelectorAll('[placeholder],[title],[aria-label],[data-confirm]').forEach(function (el) {
      if (shouldSkip(el)) return;
      ['placeholder', 'title', 'aria-label', 'data-confirm'].forEach(function (attr) {
        var val = el.getAttribute(attr);
        if (!val) return;
        var tr = translatePhrase(val);
        if (tr !== null && tr !== val) el.setAttribute(attr, tr);
      });
    });
  }

  function boot() {
    if (document.title) {
      var tt = translatePhrase(document.title);
      if (tt !== null && tt !== document.title) document.title = tt;
    }
    translateTree(document.body);

    var pending = false;
    var mutating = false;
    var pendingNodes = new Set();
    var obs = new MutationObserver(function (mutations) {
      if (mutating) return;
      for (var i = 0; i < mutations.length; i++) {
        var m = mutations[i];
        if (m.type === 'childList') {
          for (var j = 0; j < m.addedNodes.length; j++) {
            pendingNodes.add(m.addedNodes[j]);
          }
        }
      }
      if (pending || pendingNodes.size === 0) return;
      pending = true;
      requestAnimationFrame(function () {
        pending = false;
        mutating = true;
        var batch = Array.from(pendingNodes);
        pendingNodes.clear();
        try {
          for (var k = 0; k < batch.length; k++) {
            var n = batch[k];
            if (!n || !document.body.contains(n)) continue;
            if (n.nodeType === 1) translateTree(n);
            else if (n.nodeType === 3 && n.parentElement && !shouldSkip(n.parentElement)) {
              var tr = translatePhrase(n.nodeValue);
              if (tr !== null && tr !== n.nodeValue) n.nodeValue = tr;
            }
          }
        } finally {
          mutating = false;
        }
      });
    });
    obs.observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }

  window.CMPI18nHi = { translateTree: translateTree, translatePhrase: translatePhrase, dict: DICT };
})();
