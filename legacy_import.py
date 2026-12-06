"""Topic seeds and ChatGPT active-branch reader from the prototype."""

TOPICS = {
 'Frontend/Angular/Change Detection': ['change detection','onpush','markforcheck','detectchanges','zoneless','zone.js'],
 'Frontend/Angular/Signals': ['angular signal','signal forms','computed signal','signal input'],
 'Frontend/Angular/RxJS': ['behaviorsubject','observable','rxjs','async pipe','subject.next'],
 'Frontend/Angular/Forms': ['reactive forms','formcontrol','formgroup','formarray','template-driven'],
 'Frontend/Angular/Dependency Injection': ['angular dependency injection','providedin','component providers','injector'],
 'Frontend/Angular/Routing': ['route guard','routerlink','activatedroute','lazy loading'],
 'Frontend/Angular/HTTP Integration': ['httpclient','http interceptor','providehttpclient'],
 'Frontend/Angular/State Management': ['ngrx','reducer','selector','store.dispatch'],
 'Frontend/React/Hooks': ['react hooks','useeffect','usestate','usememo'],
 'Frontend/Blazor/Components': ['blazor','radzen'],
 'Backend/C# and .NET/Async Programming': ['async/await','cancellationtoken','task.whenall','task.whenany','async await'],
 'Backend/C# and .NET/OOP': ['polymorphism','abstract class','inheritance','encapsulation','interface segregation'],
 'Backend/ASP.NET Core/Web API': ['asp.net core','web api','controller','middleware','model binding','rest api','problem details'],
 'Backend/Entity Framework Core/Query Performance': ['asnotracking','n+1','entity framework','iqueryable','ienumerable','ef core'],
 'Backend/API/OData': ['odata','$filter','$orderby','$expand'],
 'Backend/Security/Authentication': ['jwt','oauth2','oauth 2','openid connect','msal','pkce'],
 'Database/SQL Server/Indexing': ['sql server index','clustered index','nonclustered','index seek','execution plan','composite index'],
 'Database/SQL Server/Querying': ['sql join','group by','window function','not exists','common table expression','cte'],
 'Database/SQL Server/Transactions': ['deadlock','transaction isolation','database lock','sql transaction'],
 'Database/NoSQL/Data Models': ['nosql','document database','mongodb','key-value database'],
 'Cloud/Azure/Cloud Fundamentals': ['iaas','paas','saas','shared responsibility','hybrid cloud','capex','opex'],
 'Cloud/Azure/Compute': ['azure functions','app service','azure virtual machine','serverless'],
 'Cloud/Azure/Storage': ['blob storage','file storage','table storage','queue storage'],
 'Cloud/Azure/Integration': ['service bus','api management','event-driven','dead letter queue'],
 'Cloud/Azure/Monitoring': ['application insights','log analytics','azure monitor'],
 'Cloud/Azure/DevOps': ['azure devops','ci/cd','pipeline deployment'],
 'System Design/Distributed Systems/Messaging': ['message queue','idempotency','message broker','eventual consistency'],
 'System Design/Architecture/Scalability': ['horizontal scaling','load balancer','microservices','distributed cache'],
 'Algorithms/Data Structures/Practice': ['leetcode','sliding window','two pointers','binary search','dynamic programming'],
}
def active_messages(conversation):
    mapping=conversation.get('mapping') or {}; current=conversation.get('current_node')
    # Prefer the currently selected conversation branch; do not mix regenerated replies.
    if current not in mapping:
        raise ValueError('Missing active conversation branch')
    nodes=[]; seen=set()
    while current in mapping and current not in seen:
        seen.add(current); node=mapping[current]; nodes.append(node); current=node.get('parent')
    result=[]
    for node in reversed(nodes):
        msg=node.get('message') or {}; role=(msg.get('author') or {}).get('role')
        if role not in ('user','assistant'): continue
        parts=(msg.get('content') or {}).get('parts') or []
        content='\n'.join(p for p in parts if isinstance(p,str)).strip()
        if content: result.append({'id': msg.get('id', ''), 'role':role,'text':content})
    return result

