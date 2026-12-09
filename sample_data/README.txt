PLANTGRAPH AI - SYNTHETIC DEMO DATASET
All data is fictional and for software testing only. Not for engineering or operational decisions.

Files:
- equipment.csv: equipment master data
- relationships.csv: directed equipment connections
- maintenance.csv: maintenance records
- plant_data.json: combined dataset
- documents/: source-like text documents and illustrative P&ID PDF

Suggested question:
Find all pumps connected to Tank T-101 and summarize their latest maintenance status.

Expected relationships:
T-101 --FEEDS--> P-101 --DISCHARGES_TO--> F-101 --CONNECTED_TO--> V-101
T-101 --FEEDS--> P-102 --DISCHARGES_TO--> F-101
