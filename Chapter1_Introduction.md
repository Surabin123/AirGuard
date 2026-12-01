# CHAPTER 1

# INTRODUCTION

Aircraft surveillance data is used to observe aircraft movement and support the study of air traffic. Automatic Dependent Surveillance–Broadcast (ADS-B) is one source of this information. Aircraft equipped with ADS-B periodically transmit reports containing available state information such as aircraft address, position, altitude, ground speed, track, vertical rate, and time. Ground receivers collect the reports, and data services make observations available to applications in a structured form.

The growing availability of aircraft state data makes it possible to study aircraft movement through software. A user can view aircraft positions on a map, follow changes in reported state, and identify observations that may require closer examination. However, the data arrives as a sequence of reports rather than as a continuous, perfectly complete record. Reports can contain missing fields, arrive at different intervals, or be unavailable when a receiver or data service does not provide an observation. An application that displays these reports must therefore retain their timestamps and source context while presenting the available information clearly.

AirGuard is a software project for viewing aircraft state observations and reviewing unusual telemetry. It connects a configured ADS-B data source to data processing, storage, assessment, and a browser-based dashboard. The system receives state-vector data, prepares records for application use, retains observations, applies available checks, and presents aircraft and assessment information to the user. The project brings these functions together so the user can move from an aircraft overview to the observations and assessment evidence associated with that aircraft.

The assessment process combines deterministic checks with optional machine-learning components. Deterministic checks evaluate conditions defined in the application, such as changes in reported movement or consistency between available fields. The project also contains a PyTorch autoencoder and a supervised ensemble using Random Forest and Gradient Boosting components. The models use engineered telemetry features and their availability depends on configuration and model artifacts. Isolation Forest is present as an offline baseline in a training workflow; it is not integrated into the backend live detector. These distinctions are important when describing AirGuard: a component in the project is not necessarily active for every live observation.

AirGuard presents an unusual result as information for investigation. A flag or model score identifies data that may warrant attention; it does not independently prove that a report is false or that an aircraft is involved in an attack. A user can review the available observation, timestamp, fields, and check or model evidence to understand why the result was produced. This keeps the system focused on software-supported monitoring and review of reported aircraft data.

## Problem Statement

Aircraft state observations are obtained from data sources and must be processed before they can be reviewed consistently. When collection, validation, storage, checks, and visualization are handled separately, it is difficult to trace a displayed aircraft state to its source observation or understand the reason for a flagged record. Missing fields and delayed reports can also affect whether a comparison is valid. A monitoring application therefore needs to organize observations, preserve available context, apply checks only where their inputs permit, and present the results in a way that supports review.

The problem addressed by this project is the development of an integrated software application that acquires configured ADS-B state data, normalizes and stores the available observations, assesses telemetry using implemented checks and available models, and provides a dashboard for aircraft and alert investigation. The application must make data and assessment information accessible without representing an unavailable check as a normal result or presenting an anomaly score as confirmed intent.

## Project Objectives

The objectives of the AirGuard project are:

1. To retrieve aircraft state observations from the configured ADS-B data provider.
2. To validate and normalize available telemetry fields while preserving source and timestamp information.
3. To store aircraft observations and assessment outcomes for current viewing and historical investigation, subject to configured retention.
4. To apply implemented rule-based checks to observations when the required fields are available.
5. To provide a browser-based interface for viewing aircraft, selecting an aircraft, and examining its reported details and track context.
6. To present alerts and their available evidence so that users can review the conditions that produced an assessment.
7. To support optional machine-learning analysis when the required configuration and model artifacts are available.
8. To keep deterministic checks, machine-learning outputs, and offline evaluation results distinguishable in the application and project report.

## AirGuard System Overview

AirGuard separates data acquisition, processing, assessment, storage, and presentation. A provider adapter obtains state vectors from the configured ADS-B service. The backend normalizes the response and validates available fields. Observations can pass through Redis Streams for asynchronous processing, while PostgreSQL stores observations and associated assessment information. The FastAPI backend exposes application data through API endpoints and a WebSocket path. The React frontend presents aircraft and investigation information through a browser dashboard.

The assessment worker evaluates the checks enabled in the application and records the outcomes. Rule-based results depend on their required telemetry inputs. Optional machine-learning components depend on model configuration and compatible artifacts. The dashboard uses the resulting application records to show aircraft state and available alert evidence. This flow allows users to examine the source data and the assessment associated with it within the same application.

### Figure 1.1 AirGuard data flow

ADS-B data provider
        ↓
Data ingestion and normalization
        ↓
Observation processing and assessment
        ↓
PostgreSQL storage
        ↓
FastAPI services and WebSocket updates
        ↓
React dashboard
        ↓
Aircraft and alert review

The flow represents the project’s software organization. The exact behavior of optional model assessment depends on the active configuration. The dashboard presents available observations and results so the user can inspect aircraft information and follow the evidence associated with an alert.

The input record is treated as an observation of an aircraft state at a particular time. Fields such as latitude, longitude, altitude, ground speed, track, and vertical rate describe reported values. The address and callsign help identify or label the observation, while timestamps indicate when the state was recorded or received. These values are not always present together. AirGuard’s processing preserves what the provider supplied and distinguishes absent values from measured values. This is necessary because a rule that depends on a particular field cannot be meaningfully evaluated when that field is missing.

Successive state observations also have a time relationship. A position difference over a short interval has a different interpretation from the same difference over a long interval. Likewise, a change in heading or altitude can only be examined when the related reports and timestamps are available. AirGuard uses the observations and derived telemetry features available to the application to support these comparisons. The checks and features provide a consistent way to review records; they do not remove the need to inspect the original values and observation interval.

The backend separates collection from assessment. The provider adapter is responsible for requesting data, while normalization prepares provider responses for the application’s internal representation. Persistence allows the application to retrieve stored observations and associated assessments rather than relying only on the most recent request. The asynchronous processing path supports assessment work separately from the user interface. The API then provides application data to the frontend, and the WebSocket path can deliver updates to connected clients. This organization makes the stages of the application easier to trace when an observation or alert is being reviewed.

The user interface is the main point of interaction with AirGuard. The dashboard gives an overview of available aircraft and allows the user to locate an aircraft and inspect its details. An aircraft view can present the available track context and reported fields. An alert view focuses attention on records with assessment results and gives the user access to the evidence maintained by the application. The interface is intended to make the underlying data easier to navigate; it does not replace the data provider or independently verify an aircraft’s position.

Rule-based assessment is useful when the project needs a visible, explicit condition to evaluate. Each check has required inputs and a condition that determines whether its result is triggered. The result can help the user identify a record for further review. The system should not treat unavailable input as evidence that the condition passed. In addition, thresholds must be interpreted with the observation interval and input quality in mind. A flag from one condition does not establish the cause of an unusual value.

Machine-learning analysis provides a separate way of scoring or classifying telemetry. The project contains an autoencoder and a supervised ensemble composed of Random Forest and Gradient Boosting components. The ensemble uses engineered telemetry features, including variation in speed, heading, and altitude rate, elapsed time between updates, and rule-derived signals. The autoencoder is based on a four-value kinematic-variation input. Training scripts and model artifacts are part of the project, but their presence alone does not establish that a model is loaded for live assessment. The live ensemble is disabled by default in the current configuration, and model behavior depends on the available artifacts and settings.

The project also contains an Isolation Forest baseline in a standalone training workflow. It provides a method for offline experimentation and model comparison, but it is not part of the backend’s live detection path. The report therefore distinguishes between implemented application behavior, optional model workflows, and offline baselines. This distinction prevents the project from claiming that every algorithm explored during training is active in operational use.

Evaluation of an anomaly detector requires examples for which the expected outcome is known. Precision, recall, F1-score, ROC-AUC, and PR-AUC can be calculated only when the dataset, label definitions, evaluation split, and scoring thresholds are specified appropriately. A controlled replay can confirm that the application processes a scenario and displays an assessment, but replay alone does not prove detection accuracy on real-world traffic. AirGuard’s results must therefore be described according to the evidence available from its own evaluation rather than borrowed from related studies.

The project combines these software elements into an application workflow: acquire state observations, prepare and retain them, assess available telemetry, and present results for user review. The project’s contribution is the integrated workflow and its implementation, while detector performance remains dependent on validation using an appropriately labeled dataset.
