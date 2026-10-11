import { greeting } from '$lib/server/greeting';
import type { PageServerLoad } from './$types';

export const load: PageServerLoad = () => ({ message: greeting('{{name}}') });
