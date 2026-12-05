# Daarul Portal LMS — User Guide

The LMS has two connected learning environments: private courses for registered schools and public courses run by independent instructors. It uses existing Daarul Portal accounts. You do not need a second account if you already use the portal.

## Before using it

1. Install the project requirements and apply the database migrations:

   ```powershell
   .\venv\Scripts\python.exe -m pip install -r requirements.txt
   .\venv\Scripts\python.exe manage.py migrate
   ```

2. Use the correct site address:
   - **School courses:** open your school's usual portal hostname, then go to `/lms/`.
   - **Open Learning:** on the school portal, select **Explore Open Learning** in the sidebar, or open the platform's root hostname and go to `/lms/marketplace/`. If you open it from a school hostname, the page redirects to the root hostname.
3. Configure private object storage before uploading files. Without it, lesson links and text still work, but file uploads are rejected with an explanation.
4. Configure the self-managed Jitsi server before scheduling live classes in Daarul Virtual Classroom. Without Jitsi, use an HTTPS external meeting link instead.

## School administrator: create courses

1. Sign in on the correct school's portal using an account with the **school administrator** role.
2. Open `/lms/` and select **Create course offering**.
3. Choose an existing class-subject assignment and academic term. Enter a title and description, then publish the offering when ready.
4. Publishing links the course to eligible active students in that class. Teachers see courses only for the classes and subjects assigned to them in the existing school records.
5. To give a teacher access, use the school's existing teacher/class/subject assignment workflow; the LMS does not create a second teacher record.
6. To approve guardian access, open **Guardian access review** or `/lms/guardian/review/`. Review each verified request and approve or reject it. Use **Revoke** to remove an existing grant.

## Teacher: build and run a school course

1. Sign in on the school's portal and open **My Courses** or `/lms/`.
2. If no course exists yet, select **Create course for my assignment**. You can only choose a class and subject in your active teaching assignments and a term belonging to the school. If an assignment is missing, ask the school administrator to update your existing class/subject assignment.
3. Open the course. If the administrator created it, it appears here when it matches one of your active teaching assignments.
4. Use the course actions to build its content:
   - **Add module:** organize by topic, week, or unit.
   - **Add lesson:** enter lesson text and, if useful, an external link.
   - **Add resource:** attach a file to a lesson or provide a resource link. Uploaded files require configured private cloud storage.
   - **Add assignment:** provide instructions, optional deadline, and maximum score.
   - **Add quiz:** create the quiz, add questions and options, then edit it and publish it. Learners get one attempt; scores are marked automatically.
   - **Post announcement / Course discussion:** publish course updates or open the shared conversation for course learners and teachers.
5. Open an assignment to review learner work. Select **Review** beside a submission to enter a score and feedback.
6. To reuse an existing school CBT quiz or exam, choose **Link CBT quiz or exam**. Only active, published exams matching the course's school, class, subject, and term are available.
7. To schedule a live class, choose **Schedule virtual class**, select **Daarul Virtual Classroom**, enter the title and start/end times, and save. Use the meeting schedule to enter as the host and manage attendance. Enrolled students can enter 15 minutes before the start time; attendance is recorded once the video connection succeeds.
8. Publish modules, lessons, assignments, quizzes, and posts individually when they are ready for learners.

## Student: learn and participate

1. Sign in to your school's portal and open `/lms/`. Published courses appear when your existing active student/class record is eligible.
2. Open a course to read lessons and download resources. Use **Mark complete** to record lesson progress.
3. Open an assignment to submit written work, a file, or an external link. After a teacher grades it, return to the assignment to see the score and feedback.
4. Open a quiz and select **Start quiz**. Observe the closing time and time limit shown; the LMS permits one attempt.
5. Read announcements and use the course discussion to exchange messages with teachers and other enrolled learners.
6. Open **Virtual classes** and select **Enter virtual classroom** at class time. Allow camera/microphone access in your browser. Use screen sharing from the meeting toolbar when needed.

## Independent learner: find an open course

1. On the platform root hostname, open `/lms/marketplace/`.
2. Browse approved instructors' published courses and open a course to read its description.
3. Create an account with **Create learner account**, or sign in with your existing account. Do not create another account if you already have one.
4. Select **Enrol in course** for immediate open enrolment, or **Request enrolment** if the instructor must approve learners.
5. Open `/lms/my-courses/` to see active enrolments, pending requests, and lesson progress. Once active, open the course to access its lessons, assignments, quizzes, discussions, and live classes.

## Independent instructor: create a public course

1. Sign in on the platform root hostname. Use an existing account or create an independent learning account.
2. Select **Apply to teach** or open `/lms/instructor/apply/`, enter your instructor information, and submit it for platform review.
3. While approval is pending, open `/lms/instructor/` and create unpublished course drafts. Drafts are visible to you but not listed publicly.
4. After a platform administrator approves your application, edit the course and publish it. Choose either open enrolment or instructor approval.
5. Open the course content page to add modules, lessons, resources, assignments, quizzes, announcements, and virtual classes.
6. Select **Enrolments** beside a course to approve or reject pending learner requests. The dashboard shows active and pending counts.

## Guardian: request read-only ward access

1. Use an ordinary portal account whose email exactly matches the guardian email registered by the school for the student. Do not create a guardian role or separate dashboard.
2. On the school's portal hostname, open `/lms/guardian/wards/` and choose **Request access to a ward**.
3. Enter the ward's admission number. Enter the verification code sent to the registered guardian email.
4. The school administrator must approve the request at `/lms/guardian/review/`.
5. Return to the guardian access page and choose **Open student portal** beside the approved ward. The portal remains read-only and limited to that ward. Choose **Leave ward portal** when finished. Access stops if the school revokes the grant or the registered guardian email no longer matches.

## Troubleshooting

- **Marketplace or registration redirects:** this is expected when opened from a school hostname. Configure `PLATFORM_ROOT_HOST` to the platform's root hostname in production. It defaults to `TENANT_BASE_DOMAIN`, except a production `localhost` default resolves to `daarulbayaan.pythonanywhere.com`.
- **File upload says storage is not configured:** configure the private object-storage environment variables in the deployment section below, then restart Django.
- **Virtual class cannot start or connect:** configure Jitsi and its JWT credentials, HTTPS certificate, DNS, and WebRTC media ports. The portal embeds the class, but the live audio/video service runs on a separate VPS.
- **A course is not visible:** school learners need an eligible published course; teachers need an active class/subject assignment; open courses must be published by an approved instructor.
- **Guardian request does not match:** confirm the admission number and that the guardian account email is identical to the email recorded on the student's school record.

## Learning environments and access

- **School courses** belong to one tenant and connect to that tenant's existing class-subject assignment and academic term. Publishing a course syncs eligible active students from that class into course enrolments. Teacher permissions derive from active teaching assignments; school administrators need an active administrator membership for that tenant. A platform superuser does not receive school LMS administration access unless they also have an active school-administrator membership for that tenant.
- **Independent courses** have no school tenant, class, or term. They belong to an independent instructor profile, and learners enrol with their existing account without a school admission or student record.
- A user may participate in both environments with one account. School memberships do not grant access to another school's records, and independent instructor status does not grant school access.
- Independent instructors apply for platform verification. Unapproved instructors can prepare drafts but cannot publish. Published independent courses appear in public discovery only when the instructor is approved.
- Open enrolment activates learners immediately. Instructor-controlled enrolment creates a pending request the course owner may approve or reject.

## Main routes

### School LMS

- `/lms/` — course list scoped to the current tenant and the current user's eligible role or enrolment.
- `/lms/manage/` — school administrator course management.
- `/lms/manage/create/` — create an offering from the tenant's existing class-subject and term records.
- `/lms/manage/<id>/edit/` and `/lms/courses/<id>/` — edit and view a tenant-owned course.
- `/lms/guardian/review/` — school-admin guardian approval queue and active grants, including revocation.

Open-learning links opened from a school tenant hostname redirect safe GET/HEAD requests to the platform root hostname. Set `PLATFORM_ROOT_HOST` in production to the actual platform root hostname (for example, `daarulbayaan.pythonanywhere.com`); do not include a scheme or path. In development it defaults to `localhost`. Write operations remain blocked on tenant hosts.

### Open learning

- `/lms/marketplace/` — discover published courses from approved independent instructors.
- `/lms/register/` — create an independent learning account without creating a school record.
- `/lms/my-courses/` — review open-course enrolments and lesson completion progress.
- `/lms/open/<id>/` — view and enrol in an independent course; instructors can also view their own drafts.
- `/lms/instructor/apply/` and `/lms/instructor/` — apply for instructor verification and manage owned courses.
- `/lms/instructor/courses/<id>/enrollments/` — review enrolment requests for an instructor's course.
- `/lms/platform/instructors/` — platform-superuser instructor verification queue.

### Course learning activities

Within an accessible course, authorized teachers/instructors can manage modules, lessons, uploaded learning resources, assignments, quizzes, announcements, and scheduled live classes. Each course has a shared conversation for currently authorized learners and the teaching team; messages and optional private attachments are scoped to that course. The conversation supports live message updates, typing and online presence, message editing/deletion, attachment previews and drag-and-drop, voice recording, and photo/video capture or selection. All live endpoints re-check course access, and guardians remain read-only. School and independent courses use the same LMS discussion behavior, while announcements remain separate. The LMS migration converts existing discussion posts and replies into conversation messages.

Course-specific school CBT links launch the existing CBT exam system and are limited to compatible school courses, classes, subjects, and terms. They support both CBT practice quizzes and real exams. Independent courses use the LMS's native multiple-choice quizzes because CBT exams are tied to school subjects and tenants.

## Guardian access

Guardians remain ordinary existing user accounts, not a new role or dashboard. Access requests verify a code sent to the guardian email already recorded on the student's record, then require school-administrator approval. An approved guardian selects a ward to use the existing student portal in read-only mode. The ward context is validated on each request, is limited to that student, and is cleared when the grant is revoked or the registered guardian email no longer matches. Guardian access cannot use interactive student-to-teacher contact.

## Virtual classes, materials, and storage (administrator reference)

### In-platform virtual classroom

New virtual classes default to **Daarul Virtual Classroom**. The class page embeds the Jitsi Meet client inside the portal; teachers enter as moderators, while enrolled students receive participant access. Rooms use unguessable IDs and short-lived signed tokens scoped to the scheduled room. Students may join 15 minutes before class; attendance is recorded after the Jitsi client confirms a connection. Teachers can still manage attendance manually. External meeting links remain available as a fallback for existing classes or schools that need them.

The conferencing interface is part of Daarul Portal, but real-time audio/video is carried by a separately deployed, self-managed Jitsi server. Without its configuration, entering a Daarul Virtual Classroom displays a setup warning instead of starting a call. As a temporary alternative, edit the class and choose an external meeting provider with an HTTPS join link. PythonAnywhere remains the Django host and serves the portal over HTTPS; it is not suitable for running the Jitsi media bridge. The Jitsi host needs a public HTTPS domain/certificate and the required WebRTC media ports open (including UDP 10000). Configure Jitsi's JWT authentication with the same app ID/secret as the portal. Do not expose the JWT secret to browsers or commit it to source control.

### Course files

Course resources and assignment submissions support file uploads (PDF and office documents, common images, audio, and video; 100 MB maximum by default). Files are stored in a **private S3-compatible bucket**, not PythonAnywhere's persistent media directory. Downloads are authorized through the course/assignment permissions and use short-lived signed URLs. The storage bucket must block public access. Uploads are disabled with a clear form error until the private object-storage credentials are configured. The size limit can be changed with `LMS_COURSE_FILE_MAX_SIZE_MB`.

The upload request passes through Django before being written to object storage, so large uploads use temporary request-processing space on the web host; the configured cap bounds this use. The files themselves are never retained on PythonAnywhere. For very large media libraries, a later direct-to-object-storage upload flow would avoid even that temporary processing use.

Jitsi screen sharing is available through the meeting interface. The application does not currently record calls or store recordings. The optional **Recording/replay link** is only an HTTPS link to a replay hosted elsewhere; leave it blank if you do not have a recording. Make sure the external host allows the intended course learners to view it.

Creating a scheduled class also creates a course announcement. Automatic scheduled email/push reminders are not implemented; delivery depends on the portal's existing notification capabilities and future integration work. No payment or subscription system is included.

## Migrations and deployment

The LMS schema changes are represented by migrations in `lms/migrations/`. Check migration status in each environment, then install the updated requirements, configure the services below, and apply any pending migrations during deployment with the project's usual backup and migration process:

```text
pip install -r requirements.txt
python manage.py migrate
```

Configure these environment variables on the Django host:

- `LMS_JITSI_DOMAIN` — hostname of the self-managed Jitsi server, without `https://`.
- `LMS_JITSI_APP_ID` and `LMS_JITSI_APP_SECRET` — values matching Jitsi's JWT authentication configuration.
- `LMS_COURSE_BUCKET_NAME`, `LMS_COURSE_STORAGE_ACCESS_KEY_ID`, `LMS_COURSE_STORAGE_SECRET_ACCESS_KEY`, and `LMS_COURSE_STORAGE_REGION` — credentials for a private S3-compatible bucket.
- `LMS_COURSE_STORAGE_ENDPOINT_URL` — optional custom S3-compatible endpoint (for example, an R2-compatible endpoint).
- `LMS_COURSE_FILE_MAX_SIZE_MB` — optional upload limit; defaults to `100`.
- `PLATFORM_ROOT_HOST` — the root hostname used for Open Learning links from school subdomains.
- `PLATFORM_ROOT_HOST` — optional root hostname used when redirecting open-learning pages away from tenant hostnames.

Deploy Jitsi separately on a VPS using the official `docker-jitsi-meet` distribution, enable JWT authentication, configure HTTPS and the public media ports, and test camera/microphone permissions from the portal's HTTPS origin. No additional video-conferencing engine is run inside Django. No credentials or external services are provisioned by this code change.

## Verification

The LMS and student portal tests cover school/open course access, course activities, CBT integration, virtual-class attendance, and guardian authorization/revocation. Project checks and migration consistency checks should be run before deployment. The existing CKEditor 4 deprecation/security warning is unrelated to the LMS changes and remains outstanding.
