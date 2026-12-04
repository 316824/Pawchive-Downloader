"""Source dispatch only; neither backend's validation or storage is modified."""
from pixiv_plugin import is_pixiv_profile, normalize_pixiv_profile

class JournalRouter:
    def __init__(self,pawchive,pixiv):self.pawchive=pawchive;self.pixiv=pixiv
    def __getattr__(self,name):return getattr(self.pawchive,name)
    def backend(self,value):
        if isinstance(value,dict):
            config=value.get('config',value)
            return self.pixiv if is_pixiv_profile(config.get('profile')) or str(value.get('id','')).startswith('pixiv_') else self.pawchive
        return self.pixiv if str(value).startswith('pixiv_') else self.pawchive
    def prepare_new(self,config,**kwargs):return self.backend(config).prepare_new(config,**kwargs)
    def create(self,config,**kwargs):return self.backend(config).create(config,**kwargs)
    def load(self,identifier):return self.backend(identifier).load(identifier)
    def save(self,job,dirty_records=None):return self.backend(job).save(job,dirty_records=dirty_records)
    def save_many(self,jobs,**kwargs):
        jobs=list(jobs)
        for backend in (self.pawchive,self.pixiv):
            group=[job for job in jobs if self.backend(job) is backend]
            if group:backend.save_many(group,**kwargs)
    def mark_post_done(self,identifier,url):return self.backend(identifier).mark_post_done(identifier,url)
    def discard(self,identifier):return self.backend(identifier).discard(identifier)
    def list_related(self,config,**kwargs):return self.backend(config).list_related(config,**kwargs)
    def list_recoverable(self):return self.pawchive.list_recoverable()+self.pixiv.list_recoverable()
    def list_recycled_ids(self):return self.pawchive.list_recycled_ids()+self.pixiv.list_recycled_ids()
    def list_recycled(self):return self.pawchive.list_recycled()+self.pixiv.list_recycled()
    def close(self):
        try:self.pixiv.close()
        finally:self.pawchive.close()

def install_snapshot_routing():
    import app_state
    original=app_state.normalize_snapshot
    if getattr(original,'_pixiv_routed',False):return
    def normalize(value):
        if not isinstance(value,dict) or not is_pixiv_profile(value.get('profile')):return original(value)
        profile=normalize_pixiv_profile(value['profile'])
        # Reuse the existing option/path validation with a valid placeholder;
        # only the validated source identity is restored in the returned data.
        result=original({**value,'profile':'https://pawchive.pw/fanbox/user/pixiv-validation'})
        result.update(profile=profile,source='pixiv');return result
    normalize._pixiv_routed=True
    app_state.normalize_snapshot=normalize
