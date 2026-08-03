Dynamic Visitor & Form Management Platform (Phase 1)

Architecture & Implementation Specification

Objective

Build an enterprise-grade Dynamic Visitor & Form Management Platformwhere administrators can create and manage configurable forms(Visitor, Interview, Vendor, Contractor, etc.) without changingapplication code. The platform must follow Clean Architecture and beextensible for future workflow automation.

1. Vision

Instead of building a hardcoded Visitor Management System, build areusable Form & Approval Engine.

Core concepts:

Dynamic Form Builder

Dynamic Submission Engine

Approval Workflow

Digital Pass / Badge Generation

Notification Engine

Audit Logging

Azure Blob Storage Integration

2. Technology Stack

Frontend

Next.js 15 (App Router)

TypeScript

Tailwind CSS

shadcn/ui

React Hook Form

Zod

TanStack Query

Framer Motion

Backend

Python 3.12

FastAPI (Async)

Beanie ODM

Motor

Pydantic v2

Database

MongoDB Atlas

File Storage

Azure Blob Storage

Store: - Visitor photos - Attachments - Generated badges - Documents

MongoDB stores only metadata and Blob URLs.

Authentication

JWT Access Token

JWT Refresh Token

Role Based Access Control (RBAC)

3. User Roles

Administrator

Manage users

Manage forms

Publish forms

Archive forms

Approve / Reject submissions

Configure workflows

Configure notifications

View dashboards

Export reports

Receptionist

Login

Select published form

Complete dynamic form

Capture photo

Upload files

Submit request

Search submissions

4. Dynamic Form Builder

Supported field types:

Text

Email

Phone

Number

Date

Time

DateTime

Textarea

Dropdown

Multi-select

Radio

Checkbox

Camera Capture

Image Upload

File Upload

Signature

QR Scanner

Section Header

Divider

Repeating Group

Field properties:

Label

Placeholder

Description

Required

Default Value

Validation Regex

Min/Max Length

Min/Max Value

Visibility

Sort Order

Tooltip

Read Only

Unique Value

5. Initial Built-in Template

Visitor Registration

Fields:

Visitor Name

Email

Phone

Company

Purpose

Host

Description

Visit Date

Visit Time

Visitor Photo

Electronic Items (repeatable)

Device Type

Brand

Model

Serial Number

Quantity

6. Workflow

Receptionist logs in.

Selects Visitor Registration template.

Completes dynamic form.

Captures photo.

Uploads attachments.

Submission status = Pending.

Acknowledgement email sent.

Admin reviews.

Admin approves/rejects.

On approval:

Generate Digital Badge

Generate QR Code

Upload badge to Azure Blob

Email secure badge link

7. MongoDB Collections

users

Authentication and profile.

roles

Role definitions.

form_templates

Stores dynamic form definitions.

form_submissions

Stores user answers.

audit_logs

Immutable audit trail.

notifications

Email/SMS history.

8. Azure Blob Containers

visitor-photos

attachments

generated-badges

9. Folder Structure

frontend/
backend/
infra/
docs/
docker/

backend/
  app/
    api/
    auth/
    core/
    models/
    repositories/
    services/
    workflows/
    notifications/
    storage/
    badge/
    audit/
    schemas/
    middleware/
    utils/
    tests/

10. API Modules

Authentication

Users

Forms

Form Builder

Form Submission

Approvals

Badge

Notifications

Audit

Files

11. Security

Argon2 password hashing

JWT authentication

RBAC

Rate limiting

Input validation

File validation

Secure HTTP headers

Immutable audit logs

12. Future Roadmap

Multi-step approvals

QR Check-in / Check-out

Security Guard role

HR Interview workflow

Contractor workflow

Vendor workflow

SMS notifications

Microsoft Teams notifications

Microsoft Entra ID integration

Analytics dashboards

Multi-tenant architecture

13. Coding Standards

Clean Architecture

SOLID Principles

Repository Pattern

Service Layer

Dependency Injection

Async-first implementation

Comprehensive testing

Environment-based configuration

Structured logging

14. Prompt for Coding Agent

Build an enterprise-grade Dynamic Form & Approval Platform using theabove architecture. The system must not hardcode visitor forms; allforms must be configurable through the Form Builder. Use MongoDB Atlaswith Beanie ODM, Azure Blob Storage for all uploaded files, FastAPI forbackend APIs, Next.js 15 for the frontend, and implement a modulararchitecture that supports future workflow expansion without majorrefactoring.