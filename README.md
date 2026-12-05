# AI Betting Autopilot 24/7 — Zero-Config Edition

Δεν χρειάζεται πλέον κανένα Sports API key (τα live scores & οι αγώνες αντλούνται αυτόματα από public feeds του ESPN + BBC/Sky/Guardian RSS).

## Επιλογή Α: 1-Click Τοπικά στο Laptop σου (Χωρίς GitHub)
1. Κάνε αποσυμπίεση τον φάκελο.
2. Κάνε διπλό κλικ στο **`START_AUTOPILOT.bat`**.
3. Αν θέλεις να βάζει και αυτόματα νέα δελτία στις 10:00 π.μ., επικόλλησε 1 δωρεάν `GEMINI_API_KEY` από το `https://aistudio.google.com/apikey`.
4. Ανοίγει αυτόματα το dashboard στο `http://localhost:8080` και τρέχει μόνο του κάθε 1 ώρα (live scores), κάθε 4 ώρες (ειδήσεις/ανάλυση) και στις 10:00 π.μ. (νέα δελτία).

## Επιλογή Β: 100% Cloud στο GitHub (Ακόμα και με κλειστό PC)
1. Φτιάξε ένα δωρεάν repo στο GitHub και ανέβασε τα αρχεία αυτού του φακέλου.
2. Πρόσθεσε μόνο **1** Secret (`GEMINI_API_KEY`) στο `Settings -> Secrets and variables -> Actions`.
3. Ενεργοποίησε το `Settings -> Pages -> main` για να βλέπεις το dashboard από το κινητό σου 24/7.
