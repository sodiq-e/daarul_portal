from django.conf import settings
from django.utils.deconstruct import deconstructible
from storages.backends.s3 import S3Storage


@deconstructible
class PrivateCourseStorage(S3Storage):
    location = 'daarul-lms'
    default_acl = None
    file_overwrite = False
    querystring_auth = True
    querystring_expire = 300

    def __init__(self, **settings_overrides):
        super().__init__(
            bucket_name=settings.LMS_COURSE_BUCKET_NAME,
            access_key=settings.LMS_COURSE_STORAGE_ACCESS_KEY_ID,
            secret_key=settings.LMS_COURSE_STORAGE_SECRET_ACCESS_KEY,
            region_name=settings.LMS_COURSE_STORAGE_REGION or None,
            endpoint_url=settings.LMS_COURSE_STORAGE_ENDPOINT_URL or None,
            **settings_overrides,
        )
